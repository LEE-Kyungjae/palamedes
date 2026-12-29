"""Offline capture verification and point-in-time conversion using host adapters."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime

from .expert_domains import COLLECTION, QUANT
from .modules import Module, run_module


def _text(obj, key):
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing {key}")
    return value.strip()


def _identifier(obj, name, *aliases):
    """DataGround uses underscored fields on rows and plain fields on captures."""
    values = {_text(obj, key) for key in (name, *aliases) if key in obj and obj[key] is not None}
    if len(values) > 1:
        raise ValueError(f"Conflicting {name}")
    return next(iter(values), None)


def _instant(value):
    instant = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    if instant.tzinfo is None:
        raise ValueError("A timezone is required")
    return instant


def _check_source(obj, capture, *, require_capture_id):
    capture_id = _identifier(obj, "source_capture_id", "_source_capture_id")
    if require_capture_id or capture_id is not None:
        if capture_id != capture["source_capture_id"]:
            raise ValueError("Mismatched source_capture_id")
    for name, aliases in (("source_id", ("_source_id",)), ("crawl_run_id", ("run_id", "_run_id")),
                          ("crawl_result_id", ("_crawl_result_id",))):
        value = _identifier(obj, name, *aliases)
        if value is not None and name in capture and value != capture[name]:
            raise ValueError(f"Mismatched {name}")


def _check_artifact(capture, artifact, linked):
    uri, checksum = linked["storage_uri"], linked["checksum"]
    _check_source(artifact, linked, require_capture_id=True)
    if (_text(capture, "content_hash") != checksum or capture.get("checksum", checksum) != checksum
            or capture.get("storage_uri", uri) != uri):
        raise ValueError("Conflicting artifact metadata")
    manifest = capture.get("artifact_manifest")
    if manifest is not None:
        if not isinstance(manifest, list):
            raise ValueError("Expected an artifact manifest list")
        matches = [item for item in manifest if isinstance(item, dict) and item.get("storage_uri") == uri]
        if len(matches) != 1:
            raise ValueError("Missing or ambiguous artifact manifest entry")
        entry = matches[0]
        _check_source(entry, linked, require_capture_id=False)
        if entry.get("checksum", checksum) != checksum:
            raise ValueError("Artifact checksum differs from manifest")


def collection_module(verify_link):
    """Accept one capture and one artifact from the DataGround host."""
    def execute(inputs, guidance):
        capture, artifact = inputs["capture"], inputs["artifact"]
        report = verify_link(capture=deepcopy(capture), artifact=deepcopy(artifact),
                             capture_count=1, artifact_count=1)
        # Only the fields consumed by the investment adapter cross the boundary.
        linked = {key: capture[key] for key in ("collected_at", "captured_at", "license_policy")
                  if key in capture}
        linked.update(source_capture_id=_text(capture, "source_capture_id"),
                      source_id=_text(capture, "source_id"),
                      checksum=_text(artifact, "checksum"), storage_uri=_text(artifact, "storage_uri"))
        for name, aliases in (("crawl_run_id", ("run_id", "_run_id")),
                              ("crawl_result_id", ("_crawl_result_id",))):
            value = _identifier(capture, name, *aliases)
            if value is not None:
                linked[name] = value
        return {"report": report, "capture": linked}

    def verify(inputs, output):
        capture, artifact, report = inputs["capture"], inputs["artifact"], output["report"]
        linked = output["capture"]
        identity, uri, checksum = linked["source_capture_id"], linked["storage_uri"], linked["checksum"]
        _check_source(capture, linked, require_capture_id=True)
        _check_artifact(capture, artifact, linked)
        expected = {"sample_capture_id": identity, "sample_artifact_capture_id": identity,
                    "sample_storage_uri": uri, "sample_checksum": checksum,
                    "sample_content_hash": checksum, "capture_count": 1, "artifact_count": 1}
        if (not isinstance(report, dict) or report.get("linked") is not True
                or report.get("status") != "ok" or report.get("missing_links") != []
                or any(report.get(key, value) != value for key, value in expected.items())):
            raise ValueError("Unverified capture or conflicting verification report")
        return (identity, checksum)

    return Module("collection", "1", COLLECTION, execute, verify)


def quant_module(from_capture):
    """Convert a curated row through the investment host's DataGround adapter."""
    def execute(inputs, guidance):
        capture = inputs["upstream"]["capture"]
        row = inputs["row"]
        _check_source(row, capture, require_capture_id=True)
        if row.get("quality_status") != "curated":
            raise ValueError("Expected a curated row")
        return from_capture(
            capture, row, subject_field="symbol", claim_field="claim",
            event_time_field="event_time", known_at_field="known_at",
            value_field="value", unit_field="unit", currency_field="currency",
        ).to_dict()

    def verify(inputs, evidence):
        capture = inputs["upstream"]["capture"]
        row = inputs["row"]
        metadata = evidence.get("metadata")
        expected = {
            "raw_capture_id": capture["source_capture_id"], "source_id": capture["source_id"],
            "quality": "curated", "subject": _text(row, "symbol"), "claim": _text(row, "claim"),
            "value": row.get("value"), "unit": row.get("unit", ""), "currency": row.get("currency", ""),
            "revision": row.get("revision", "original"), "citation_anchor": row.get("citation_anchor", ""),
            "license_policy": capture.get("license_policy", "unknown"),
        }
        lineage = row.get("transformation_lineage", ())
        received = evidence.get("transformation_lineage", ())
        if (not isinstance(metadata, dict)
                or any(metadata.get(k) != capture.get(k) for k in ("checksum", "storage_uri", "crawl_run_id"))
                or any(evidence.get(k) != v or type(evidence.get(k)) is not type(v) for k, v in expected.items())
                or not isinstance(lineage, (list, tuple)) or not isinstance(received, (list, tuple))
                or not all(isinstance(step, str) and step.strip() for step in lineage)
                or tuple(received) != tuple(lineage)):
            raise ValueError("Evidence lost capture or row identity")
        event, known, collected = (
            _instant(_text(evidence, key)) for key in ("event_time", "known_at", "collected_at")
        )
        if (event != _instant(_text(row, "event_time"))
                or known != _instant(_text(row, "known_at"))
                or collected != _instant(capture.get("collected_at") or _text(capture, "captured_at"))
                or not event <= known <= collected <= _instant(_text(inputs, "cutoff"))):
            raise ValueError("Evidence unavailable at decision cutoff")
        return (_text(evidence, "evidence_id"), evidence["raw_capture_id"])

    return Module("quant", "1", QUANT, execute, verify, upstream_domain="collection",
                  observation_fields=("evidence_id", "claim"))


def capture_to_quant(capture, artifact, row, *, cutoff, verify_link, from_capture, record):
    """Verify the link before invoking the investment adapter. No trading or ingestion."""
    source = run_module(collection_module(verify_link), "Source Capture",
                        {"capture": capture, "artifact": artifact}, record=record)
    return run_module(quant_module(from_capture), "Point-in-Time Analysis",
                      {"row": row, "cutoff": cutoff}, parent=source, record=record)
