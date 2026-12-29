"""Offline capture verification and point-in-time conversion using host adapters."""

from __future__ import annotations

from datetime import datetime

from .expert_domains import COLLECTION, QUANT
from .modules import Module, run_module


def _text(obj, key):
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing {key}")
    return value.strip()


def _instant(value):
    instant = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    if instant.tzinfo is None:
        raise ValueError("A timezone is required")
    return instant


def collection_module(verify_link):
    """Accept one capture and one artifact from the DataGround host."""
    def execute(inputs, guidance):
        capture, artifact = inputs["capture"], inputs["artifact"]
        report = verify_link(capture=capture, artifact=artifact, capture_count=1, artifact_count=1)
        return {"report": report, "capture": {
            **capture, "checksum": artifact.get("checksum"), "storage_uri": artifact.get("storage_uri")
        }}

    def verify(inputs, output):
        capture, artifact, report = inputs["capture"], inputs["artifact"], output["report"]
        identity = _text(capture, "source_capture_id")
        uri = _text(artifact, "storage_uri")
        checksum = _text(artifact, "checksum")
        if (report.get("linked") is not True or report.get("status") != "ok"
                or report.get("missing_links") != []
                or _text(artifact, "source_capture_id") != identity
                or _text(capture, "content_hash") != checksum
                or capture.get("checksum", checksum) != checksum
                or capture.get("storage_uri", uri) != uri):
            raise ValueError("Unverified capture or conflicting artifact metadata")
        _text(capture, "source_id")
        return (identity, checksum)

    return Module("collection", "1", COLLECTION, execute, verify)


def quant_module(from_capture):
    """Convert a curated row through the investment host's DataGround adapter."""
    def execute(inputs, guidance):
        capture = inputs["upstream"]["capture"]
        row = inputs["row"]
        if _text(row, "source_capture_id") != _text(capture, "source_capture_id"):
            raise ValueError("Row belongs to another capture")
        if row.get("source_id", capture["source_id"]) != capture["source_id"]:
            raise ValueError("Row belongs to another source")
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
        if (evidence["raw_capture_id"] != capture["source_capture_id"]
                or evidence["source_id"] != capture["source_id"]
                or evidence["metadata"]["checksum"] != capture["checksum"]
                or evidence["metadata"]["storage_uri"] != capture["storage_uri"]
                or evidence["quality"] != "curated"
                or evidence.get("value") != row.get("value")
                or tuple(evidence.get("transformation_lineage", ())) != tuple(row.get("transformation_lineage", ()))
                or evidence["subject"] != _text(row, "symbol")
                or evidence["claim"] != _text(row, "claim")):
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

    return Module("quant", "1", QUANT, execute, verify, upstream_domain="collection")


def capture_to_quant(capture, artifact, row, *, cutoff, verify_link, from_capture, record):
    """Verify the link before invoking the investment adapter. No trading or ingestion."""
    source = run_module(collection_module(verify_link), "Source Capture",
                        {"capture": capture, "artifact": artifact}, record=record)
    return run_module(quant_module(from_capture), "Point-in-Time Analysis",
                      {"row": row, "cutoff": cutoff}, parent=source, record=record)
