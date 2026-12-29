"""Offline capture verification and point-in-time conversion using host adapters."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import re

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


_STAMP = re.compile(
    r"(\d{4}-\d{2}-\d{2}|\d{8})[Tt ]"
    r"(\d{2}:\d{2}(?::\d{2})?|\d{4}(?:\d{2})?)"
    r"(?:[.,](\d+))?(Z|[+-](?:[01]\d|2[0-3])(?::?[0-5]\d)?)",
    re.ASCII,
)


def _instant(value: str) -> tuple[datetime, str]:
    """Order instants exactly. Keep the host's original timestamp in the evidence."""
    match = _STAMP.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise ValueError("Expected an ISO timestamp with a timezone")
    day, clock, fraction, zone = match.groups()
    # Normalize compact forms for Python versions before 3.11.
    if len(day) == 8:
        day = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    if ":" not in clock:
        clock = ":".join(clock[i:i + 2] for i in range(0, len(clock), 2))
    if fraction and len(clock) != 8:
        raise ValueError("A fractional timestamp requires whole seconds")
    if zone == "Z":
        zone = "+00:00"
    elif len(zone) == 3:
        zone += ":00"
    elif len(zone) == 5:
        zone = zone[:3] + ":" + zone[3:]
    whole = datetime.fromisoformat(f"{day}T{clock}{zone}")
    # After removing trailing zeros, lexicographic order of the digits is
    # the exact fractional order, including digits beyond microseconds.
    return whole, (fraction or "").rstrip("0")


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
    if "license_policy" in obj and obj["license_policy"] != capture.get("license_policy", "unknown"):
        raise ValueError("Mismatched license_policy")


def _matching_artifact(manifest, uri):
    if not isinstance(manifest, list):
        raise ValueError("Expected an artifact manifest list")
    matches = [item for item in manifest if isinstance(item, dict) and item.get("storage_uri") == uri]
    if len(matches) != 1:
        raise ValueError("Missing or ambiguous artifact manifest entry")
    return matches[0]


def _position(*records):
    """Compare the row coordinates that DataGround repeats across capture, artifact and row."""
    indices, locations = set(), set()

    def add_index(index):
        if index is not None:
            if type(index) is not int or index < 0:
                raise ValueError("Invalid record_index")
            indices.add(index)

    for record in records:
        for key in ("record_index", "_record_index"):
            add_index(record.get(key))
        for key in ("source_location", "_source_location"):
            location = record.get(key)
            if location is not None:
                if not isinstance(location, dict):
                    raise ValueError("Invalid source location")
                add_index(location.get("record_index"))
        if record.get("staging_location") is not None:
            locations.add(_text(record, "staging_location"))
        if record.get("staging_id") is not None and record.get("staging_collection") is not None:
            locations.add(f"{_text(record, 'staging_collection')}/{_text(record, 'staging_id')}")
    if len(indices) > 1 or len(locations) > 1:
        raise ValueError("Inconsistent record_index or staging location")
    result = {}
    if indices:
        result["record_index"] = indices.pop()
    if locations:
        result["staging_location"] = locations.pop()
    return result


def _check_artifact(capture, artifact, linked):
    uri, checksum = linked["storage_uri"], linked["checksum"]
    _check_source(artifact, linked, require_capture_id=True)
    if (_text(capture, "content_hash") != checksum or capture.get("checksum", checksum) != checksum
            or capture.get("storage_uri", uri) != uri):
        raise ValueError("Conflicting artifact metadata")
    manifest = capture.get("artifact_manifest")
    if manifest is not None:
        entry = _matching_artifact(manifest, uri)
        _check_source(entry, linked, require_capture_id=False)
        if entry.get("checksum", checksum) != checksum:
            raise ValueError("Artifact checksum differs from manifest")


def _row_artifacts(row, capture, position):
    uri, checksum = capture["storage_uri"], capture["checksum"]
    entries = []
    for name in ("_source_artifacts", "source_artifacts"):
        if name in row:
            entry = _matching_artifact(row[name], uri)
            _check_source(entry, capture, require_capture_id=False)
            if entry.get("checksum", checksum) != checksum:
                raise ValueError("Row artifact checksum mismatch")
            entries.append(entry)
    _position(position, row, *entries)
    keys = {_text(item, "metadata_key") for item in (position, *entries)
            if item.get("metadata_key") is not None}
    if len(keys) > 1:
        raise ValueError("Row artifact metadata key mismatch")
    key = next(iter(keys), None)
    if key is None:
        key = next((name for name in ("raw_uri", "_raw_uri", "storage_uri") if name in row), None)
    if key is not None and key.endswith("_uri"):
        names = ("raw_uri", "_raw_uri") if key in ("raw_uri", "_raw_uri") else (key,)
        if any(row.get(name, uri) != uri for name in names):
            raise ValueError("Row artifact URI mismatch")
        if any(row.get(f"{name}_checksum", checksum) != checksum for name in names):
            raise ValueError("Row artifact checksum mismatch")
    if key in (None, "raw_uri", "_raw_uri") and row.get("checksum", checksum) != checksum:
        raise ValueError("Row artifact checksum mismatch")


def _check_quant_input(inputs):
    upstream, row = inputs["upstream"], inputs.get("row")
    capture = upstream["capture"]
    if not isinstance(row, dict) or row.get("quality_status") != "curated":
        raise ValueError("Expected a curated row")
    _check_source(row, capture, require_capture_id=True)
    _row_artifacts(row, capture, upstream.get("position", {}))
    value = row.get("value")
    if value is not None and (type(value) not in (int, float, str)
                              or (isinstance(value, str) and not value.strip())):
        raise ValueError("Expected a numeric or text observation")
    event = _instant(_text(row, "event_time"))
    known = _instant(_text(row, "known_at"))
    collected = _instant(_text(capture, "collected_at" if capture.get("collected_at") else "captured_at"))
    if not event <= known <= collected <= _instant(_text(inputs, "cutoff")):
        raise ValueError("Evidence unavailable at decision cutoff")


def _check_use(inputs, require_entitlement):
    """Let the investment host resolve an explicit entitlement at the time of use."""
    capture, row = inputs["upstream"]["capture"], inputs["row"]
    policy = capture.get("license_policy", "unknown")
    if not isinstance(policy, str) or not policy.strip():
        raise ValueError("Invalid license_policy")
    kind, _, identity = policy.partition(":")
    if kind.strip().casefold() != "entitlement":
        if "use" in inputs:
            raise PermissionError("Expected an entitlement on the source capture")
        return
    if kind != "entitlement" or not identity or identity.strip() != identity:
        raise PermissionError("Invalid capture entitlement")
    use = inputs.get("use")
    if (not callable(require_entitlement) or not isinstance(use, dict)
            or set(use) != {"provider", "dataset_id", "purpose", "as_of"}):
        raise PermissionError("A host entitlement check and explicit use are required")
    scope = {key: _text(use, key) for key in use}
    for key in ("provider", "dataset_id"):
        if any(key in record and record[key] != scope[key] for record in (capture, row)):
            raise PermissionError("Use does not match the source dataset")
    instant = _instant(scope["as_of"])
    grant = require_entitlement(entitlement_id=identity, **scope)
    if (not isinstance(grant, dict) or grant.get("entitlement_id") != identity
            or any(grant.get(key) != scope[key] for key in ("provider", "dataset_id"))
            or not isinstance(grant.get("permitted_purposes"), (list, tuple))
            or scope["purpose"] not in grant["permitted_purposes"]
            or _instant(_text(grant, "registered_at")) > instant
            or _instant(_text(grant, "effective_at")) > instant
            or (grant.get("expires_at") is not None and _instant(_text(grant, "expires_at")) <= instant)):
        raise PermissionError("Host entitlement does not cover this use")


def collection_module(verify_link):
    """Accept one capture and one artifact from the DataGround host."""
    def execute(inputs, guidance):
        capture, artifact = inputs["capture"], inputs["artifact"]
        report = verify_link(capture=deepcopy(capture), artifact=deepcopy(artifact),
                             capture_count=1, artifact_count=1)
        # Only the fields consumed by the investment adapter cross the boundary.
        linked = {key: capture[key] for key in ("collected_at", "captured_at", "license_policy",
                                                "provider", "dataset_id")
                  if key in capture}
        linked.update(source_capture_id=_text(capture, "source_capture_id"),
                      source_id=_text(capture, "source_id"),
                      checksum=_text(artifact, "checksum"), storage_uri=_text(artifact, "storage_uri"))
        for name, aliases in (("crawl_run_id", ("run_id", "_run_id")),
                              ("crawl_result_id", ("_crawl_result_id",))):
            value = _identifier(capture, name, *aliases)
            if value is not None:
                linked[name] = value
        manifest = capture.get("artifact_manifest")
        entry = _matching_artifact(manifest, linked["storage_uri"]) if manifest is not None else {}
        position = _position(capture, artifact, entry)
        if artifact.get("metadata_key") or entry.get("metadata_key"):
            position["metadata_key"] = artifact.get("metadata_key") or entry["metadata_key"]
            if entry.get("metadata_key", position["metadata_key"]) != position["metadata_key"]:
                raise ValueError("Conflicting artifact metadata key")
        return {"report": report, "capture": linked, "position": position}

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


def quant_module(from_capture, *, require_entitlement=None):
    """Convert a curated row through the investment host's DataGround adapter."""
    def check_input(inputs):
        _check_quant_input(inputs)
        _check_use(inputs, require_entitlement)

    def execute(inputs, guidance):
        capture = inputs["upstream"]["capture"]
        row = inputs["row"]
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

    # An entitlement for local research does not authorize sharing the claim with a model.
    fields = ("evidence_id", "claim") if require_entitlement is None else None
    return Module("quant", "2", QUANT, execute, verify, upstream_domain="collection",
                  observation_fields=fields, check_input=check_input)


def capture_to_quant(capture, artifact, row, *, cutoff, verify_link, from_capture, record,
                     use=None, require_entitlement=None):
    """Verify the link before invoking the investment adapter. No trading or ingestion."""
    source = run_module(collection_module(verify_link), "Source Capture",
                        {"capture": capture, "artifact": artifact}, record=record)
    inputs = {"row": row, "cutoff": cutoff}
    if use is not None:
        inputs["use"] = use
    return run_module(quant_module(from_capture, require_entitlement=require_entitlement),
                      "Point-in-Time Analysis", inputs, parent=source, record=record)
