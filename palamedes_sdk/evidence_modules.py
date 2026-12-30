"""Offline capture verification and point-in-time conversion using host adapters."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from functools import partial
import re
from typing import Optional

from palamedes_observe import fingerprint

from .dataground_artifacts import StoredArtifactCheck, check_delivery_reference, delivery_manifest, valid_stored_checks
from .expert_domains import COLLECTION, QUANT
from .expert_prompt import SelectionContext
from .expert_review import ModuleReview, verify_module_prompt
from .modules import InputChecks, Module, SourcePolicy, _fingerprint_id, run_module


_COLLECTION_VERSION = "1"
_COLLECTION_SOURCE = SourcePolicy((("collection", _COLLECTION_VERSION),))
_ROW_VERSION = "2"
_STORED_VERSION = "3"
_RECORD_CHECK = "captured_record_against_content_hash"
_RECORD_FIELDS = ("symbol", "claim", "event_time", "known_at", "value", "unit", "currency", "revision", "citation_anchor")


def _check_collection_receipt(source):
    _COLLECTION_SOURCE.require((source,))
    if source.get("parent_id", "") is not None or "observation_fields" in source:
        raise ValueError("Expected an independent collection receipt without a projection")
    if source.get("input_checks", []) not in ([], [_RECORD_CHECK]):
        raise ValueError("Unsupported collection input checks")


def verify_capture_versions(source: dict, quant: dict) -> None:
    """Check versions and declared checks after verifying the two-receipt chain."""
    _check_collection_receipt(source)
    version = quant["version"]
    if quant["domain"] != "quant" or version not in (_ROW_VERSION, _STORED_VERSION):
        raise ValueError("Unsupported Quant capture version")
    if version == _STORED_VERSION:
        if not valid_stored_checks(quant.get("input_checks")):
            raise ValueError("Missing or inconsistent stored artifact checks")
    elif "input_checks" in quant:
        raise ValueError("Unexpected checks for a Quant row")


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


def _check_artifact(capture, artifact, linked, *, record_hash=False):
    uri, checksum = linked["storage_uri"], linked["checksum"]
    _check_source(artifact, linked, require_capture_id=True)
    if ((not record_hash and _text(capture, "content_hash") != checksum)
            or capture.get("checksum", checksum) != checksum
            or capture.get("storage_uri", uri) != uri):
        raise ValueError("Conflicting artifact metadata")
    manifest = capture.get("artifact_manifest")
    if manifest is not None:
        entry = _matching_artifact(manifest, uri)
        _check_source(entry, linked, require_capture_id=False)
        if entry.get("checksum", checksum) != checksum:
            raise ValueError("Artifact checksum differs from manifest")


def _row_artifacts(row, capture, position, delivery):
    uri, checksum = capture["storage_uri"], capture["checksum"]
    entries = []
    for name in ("_source_artifacts", "source_artifacts"):
        if name in row:
            entry = _matching_artifact(row[name], uri)
            _check_source(entry, capture, require_capture_id=False)
            if entry.get("checksum", checksum) != checksum:
                raise ValueError("Row artifact checksum mismatch")
            check_delivery_reference(delivery, entry)
            entries.append(entry)
    resolved = _position(position, row, *entries)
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
    return resolved.get("record_index")


def _check_record_hash(inputs):
    if not isinstance(inputs.get("capture"), dict) or not isinstance(inputs.get("artifact"), dict):
        raise ValueError("Expected a capture and artifact")
    if "capture_record" not in inputs:
        return None
    record = inputs["capture_record"]
    if not isinstance(record, dict) or not record or fingerprint(record) != inputs["capture"].get("content_hash"):
        raise ValueError("Captured record hash mismatch")
    return InputChecks((_RECORD_CHECK,))


def _check_capture_record(record, capture, linked, position, entry, delivery):
    """Bind the hashed record, capture manifest and delivered file before verifying the link."""
    if (not delivery or entry.get("checksum") != linked["checksum"]
            or _position(record).get("record_index") is None
            or _position(capture).get("record_index") is None):
        raise ValueError("Captured record needs an indexed capture and a delivered artifact")
    _check_source(record, linked, require_capture_id=True)
    reference = _matching_artifact(record.get("_source_artifacts"), linked["storage_uri"])
    if reference.get("checksum") != linked["checksum"]:
        raise ValueError("Captured record does not reference the selected checksum")
    _row_artifacts(record, linked, position, delivery)
    # Retain no private pre-staging values in the handoff to the consumer.
    position["record_values"] = {key: fingerprint(record[key]) for key in _RECORD_FIELDS if key in record}


def _check_link_report(linked, report, record_hash):
    identity, checksum = _text(linked, "source_capture_id"), _text(linked, "checksum")
    expected = {"sample_capture_id": identity, "sample_artifact_capture_id": identity,
                "sample_storage_uri": _text(linked, "storage_uri"), "sample_checksum": checksum,
                "sample_content_hash": None if record_hash else checksum, "capture_count": 1, "artifact_count": 1}
    if (not isinstance(report, dict) or report.get("linked") is not True
            or report.get("status") != "ok" or report.get("missing_links") != []
            or any(key in report and (type(report[key]) is not type(value) or report[key] != value)
                   for key, value in expected.items())):
        raise ValueError("Unverified capture or conflicting verification report")
    return identity, checksum


def _check_delivery_time(delivery):
    committed = _instant(_text(delivery, "metadata_committed_at"))
    if "uploaded_at" in delivery and _instant(_text(delivery, "uploaded_at")) > committed:
        raise ValueError("Delivery committed before upload")


def _check_collection_parent(receipt, output):
    """Recheck the collection contract before the consumer can invoke any adapter."""
    _check_collection_receipt(receipt)
    linked, position = output.get("capture"), output.get("position")
    if (not isinstance(linked, dict) or not isinstance(position, dict)
            or set(output) - {"capture", "position", "report", "delivery"}):
        raise ValueError("Invalid collection output")
    _text(linked, "source_id")
    record_hash = "input_checks" in receipt
    identities = _check_link_report(linked, output.get("report"), record_hash)
    if receipt["evidence_ids"] != list(identities):
        raise ValueError("Capture differs from the collection receipt")
    if "delivery" in output:
        delivery = output["delivery"]
        if (not isinstance(delivery, dict) or delivery_manifest(delivery, {}) != delivery
                or any(delivery[key] != linked[key] for key in ("storage_uri", "checksum"))):
            raise ValueError("File delivery differs from the capture")
        _check_delivery_time(delivery)
    if record_hash != ("record_values" in position):
        raise ValueError("Collection checks differ from the captured record")
    if record_hash:
        values = position["record_values"]
        if ("delivery" not in output or _position(position).get("record_index") is None
                or not isinstance(values, dict) or set(values).difference(_RECORD_FIELDS)
                or not all(map(_fingerprint_id, values.values()))):
            raise ValueError("Invalid captured record binding")


def _available_capture(upstream):
    """Keep source timestamps intact while projecting the earliest usable time for Quant."""
    capture = dict(upstream["capture"])
    delivery = upstream.get("delivery")
    if delivery is not None:
        collected = _text(capture, "collected_at" if capture.get("collected_at") else "captured_at")
        capture["collected_at"] = max(collected, delivery["metadata_committed_at"], key=_instant)
    return capture


def _check_quant_row(upstream, row):
    capture = upstream["capture"]
    if not isinstance(row, dict) or row.get("quality_status") != "curated":
        raise ValueError("Expected a curated row")
    for key in ("symbol", "claim"):
        _text(row, key)
    _check_source(row, capture, require_capture_id=True)
    position = upstream.get("position", {})
    index = _row_artifacts(row, capture, position, upstream.get("delivery"))
    if any(key not in row or fingerprint(row[key]) != expected
           for key, expected in position.get("record_values", {}).items()):
        raise ValueError("Curated observation differs from the captured record")
    value = row.get("value")
    if value is not None and (type(value) not in (int, float, str)
                              or (isinstance(value, str) and not value.strip())):
        raise ValueError("Expected a numeric or text observation")
    event = _instant(_text(row, "event_time"))
    known = _instant(_text(row, "known_at"))
    collected = _instant(_text(capture, "collected_at" if capture.get("collected_at") else "captured_at"))
    captured = _instant(_text(capture, "captured_at")) if capture.get("captured_at") else collected
    usable = _available_capture(upstream)
    available = _instant(usable.get("collected_at") or usable["captured_at"])
    if not event <= known <= captured <= collected <= available:
        raise ValueError("Evidence unavailable at decision cutoff")
    return index, available


def _check_quant_input(inputs):
    index, available = _check_quant_row(inputs["upstream"], inputs.get("row"))
    if available > _instant(_text(inputs, "cutoff")):
        raise ValueError("Evidence unavailable at decision cutoff")
    return index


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
    available = _available_capture(inputs["upstream"])
    if instant < _instant(available.get("collected_at") or available["captured_at"]):
        raise PermissionError("Use precedes source availability")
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
        result = {"capture": linked, "position": position}
        delivery = delivery_manifest(artifact, entry)
        if delivery is not None:
            result["delivery"] = delivery
            _check_delivery_time(delivery)
        reference = deepcopy(capture)
        if "capture_record" in inputs:
            # DataGround promotion hashes the entire pre-staging record. Only the
            # selected manifest entry and reader can attest to the file checksum.
            _check_capture_record(inputs["capture_record"], capture, linked, position, entry, delivery)
            del reference["content_hash"]
        result["report"] = verify_link(capture=reference, artifact=deepcopy(artifact),
                                       capture_count=1, artifact_count=1)
        return result

    def verify(inputs, output):
        capture, artifact, report = inputs["capture"], inputs["artifact"], output["report"]
        linked = output["capture"]
        _check_source(capture, linked, require_capture_id=True)
        record_hash = "capture_record" in inputs
        _check_artifact(capture, artifact, linked, record_hash=record_hash)
        return _check_link_report(linked, report, record_hash)

    return Module("collection", _COLLECTION_VERSION, COLLECTION, execute, verify, check_input=_check_record_hash)


def quant_module(from_capture, *, require_entitlement=None, stored_artifact=None):
    """Convert a curated row through the investment host's DataGround adapter."""
    def check_input(inputs):
        index = _check_quant_input(inputs)
        _check_use(inputs, require_entitlement)
        delivery = inputs["upstream"].get("delivery")
        if delivery is not None or stored_artifact is not None:
            if not isinstance(stored_artifact, StoredArtifactCheck):
                raise ValueError("File delivery requires a registered artifact check")
            return stored_artifact.check(delivery, inputs["row"], index)

    def execute(inputs, guidance):
        capture = _available_capture(inputs["upstream"])
        row = inputs["row"]
        return from_capture(
            capture, row, subject_field="symbol", claim_field="claim",
            event_time_field="event_time", known_at_field="known_at",
            value_field="value", unit_field="unit", currency_field="currency",
        ).to_dict()

    def verify(inputs, evidence):
        capture = _available_capture(inputs["upstream"])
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
    version = _ROW_VERSION if stored_artifact is None else _STORED_VERSION
    return Module("quant", version, QUANT, execute, verify, upstream_domain="collection",
                  observation_fields=fields, check_input=check_input, source_policy=_COLLECTION_SOURCE,
                  check_parent=_check_collection_parent)


def _reviewed_step(module, default_request, review):
    """Check both hosts' policy before reading a row, resolving a reference or writing receipts."""
    if review is None:
        return partial(run_module, module, default_request)
    if (not isinstance(review, ModuleReview) or not isinstance(review.packet, dict)
            or not isinstance(review.expected_preview, dict) or not isinstance(review.selection, SelectionContext)):
        raise ValueError("Expected a module review with a packet and preview")
    saved = deepcopy(review)
    verify_module_prompt(module, saved.request, saved.packet, selection=saved.selection,
                         expected_preview=saved.expected_preview)
    # run_module rechecks the same snapshot and binds each receipt to it.
    return partial(run_module, module, saved.request, prepared_prompt=saved.packet,
                   selection=saved.selection, expected_preview=saved.expected_preview)


def _collection_step(verify_link, review):
    return _reviewed_step(collection_module(verify_link), "Source Capture", review)


def _quant_step(from_capture, require_entitlement, stored_artifact, review):
    module = quant_module(from_capture, require_entitlement=require_entitlement, stored_artifact=stored_artifact)
    return _reviewed_step(module, "Point-in-Time Analysis", review)


def _collect_capture(capture, artifact, capture_record, collect, record):
    source_inputs = {"capture": capture, "artifact": artifact}
    if capture_record is not None:
        source_inputs["capture_record"] = capture_record
    return collect(source_inputs, record=record)


def _convert_capture(source, row, *, cutoff, convert, record, use):
    inputs = {"row": row, "cutoff": cutoff}
    if use is not None:
        inputs["use"] = use
    return convert(inputs, parent=source, record=record)


def capture_to_quant(capture, artifact, row, *, cutoff, verify_link, from_capture, record,
                     use=None, require_entitlement=None, stored_artifact=None, capture_record=None,
                     collection_review: Optional[ModuleReview] = None, quant_review: Optional[ModuleReview] = None):
    """Verify the link before invoking the investment adapter. No trading or ingestion."""
    collect = _collection_step(verify_link, collection_review)
    convert = _quant_step(from_capture, require_entitlement, stored_artifact, quant_review)
    row, use = deepcopy(row), deepcopy(use)
    source = _collect_capture(capture, artifact, capture_record, collect, record)
    return _convert_capture(source, row, cutoff=cutoff, convert=convert, record=record, use=use)
