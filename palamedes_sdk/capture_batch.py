"""Coalesce identical DataGround deliveries before running the existing host checks."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

from palamedes_observe import fingerprint

from .evidence_modules import _collect_capture, _collection_step, _convert_capture, _quant_step, verify_capture_versions
from .expert_review import ModuleReview, _review_receipt_fields
from .modules import Outcome, _check_data, _ids, verify_receipt_chain
from .recording import Recorder, require_recorder
from .review_usage import MeteredReview, summarize_metered_review


@dataclass(frozen=True)
class CaptureSubmission:
    """The host provides a stable business record ID within a single source."""

    record_id: str
    capture: dict
    artifact: dict
    row: dict
    capture_record: Optional[dict] = None
    use: Optional[dict] = None


@dataclass(frozen=True)
class CaptureBatch:
    """Input order including retries, and one Quant outcome and source receipt per evidence ID."""

    evidence_ids: tuple[str, ...]
    by_evidence: dict[str, tuple[Outcome, dict]] = field(repr=False)


def _submission_key(item, index):
    if (not isinstance(item, CaptureSubmission)
            or not all(isinstance(part, dict) for part in (item.capture, item.artifact, item.row))
            or any(part is not None and not isinstance(part, dict) for part in (item.capture_record, item.use))):
        raise ValueError(f"Invalid capture submission at index {index}")
    key = (item.capture.get("source_id"), item.record_id, item.row.get("revision"))
    if any(not isinstance(value, str) or not value or value.strip() != value for value in key):
        raise ValueError(f"Expected source_id, record_id and revision at index {index}")
    return key


def _unique_submissions(submissions):
    # Snapshot each item before advancing a generator that might reuse the same row.
    pending, seen, order = {}, set(), []
    for index, original in enumerate(submissions):
        item = deepcopy(original)
        key = _submission_key(item, index)
        payload = (item.capture, item.artifact, item.row, item.capture_record, item.use)
        _check_data(payload)
        digest = fingerprint(payload)
        if key in pending:
            if pending[key][0] != digest:
                raise ValueError(f"Conflicting delivery for the same revision at index {index}")
        elif digest in seen:
            raise ValueError(f"Identical delivery with different record IDs at index {index}")
        else:
            pending[key] = (digest, item)
            seen.add(digest)
        order.append(key)
    if not order:
        raise ValueError("Expected at least one capture submission")
    return pending, order


def capture_batch_to_quant(
    submissions: Iterable[CaptureSubmission], *, cutoff: str, verify_link: Callable,
    from_capture: Callable, record: Recorder, require_entitlement=None, stored_artifact=None,
    collection_review: Optional[ModuleReview] = None, quant_review: Optional[ModuleReview] = None,
) -> CaptureBatch:
    """Check one finite batch. Each run rechecks access, file contents and the decision cutoff.

    Resolve conflicting submissions before any host calls. Once checks start, the host
    keeps its individual receipts even if a later item fails. Only a complete batch is returned.
    """
    require_recorder(record)
    collect = _collection_step(verify_link, collection_review)
    convert = _quant_step(from_capture, require_entitlement, stored_artifact, quant_review)
    pending, order = _unique_submissions(submissions)
    identities, by_evidence = {}, {}
    receipts = []

    def remember(receipt):
        receipts.append(deepcopy(receipt))
        return record(receipt)

    for key, (_, item) in pending.items():
        receipts.clear()
        source = _collect_capture(item.capture, item.artifact, item.capture_record, collect, remember)
        result = _convert_capture(source, item.row, cutoff=cutoff, convert=convert, record=remember, use=item.use)
        verify_receipt_chain(receipts, result.receipt_id)
        identity = result.checked_output("quant")["evidence_id"]
        if identity != result.receipt["evidence_ids"][0]:
            raise ValueError("Evidence ID differs from the recorded identifier")
        if identity in by_evidence:
            raise ValueError("Different capture submissions returned the same evidence ID")
        identities[key] = identity
        by_evidence[identity] = result, receipts[0]
    return CaptureBatch(tuple(identities[key] for key in order), by_evidence)


def _check_capture_batch(batch, expected=None):
    if (not isinstance(batch, CaptureBatch) or not isinstance(batch.evidence_ids, tuple)
            or not _ids(batch.evidence_ids) or not isinstance(batch.by_evidence, dict)
            or set(batch.evidence_ids) != set(batch.by_evidence)):
        raise ValueError("Capture batch must have exactly one result per evidence ID")
    tips, producer_scope = [], None
    # Use the original submission order even when a store reorders the mapping.
    for identity in dict.fromkeys(batch.evidence_ids):
        pair = batch.by_evidence[identity]
        if not isinstance(pair, tuple) or len(pair) != 2 or not isinstance(pair[0], Outcome):
            raise ValueError("Expected a Quant outcome and a collection receipt")
        result, source = pair
        verify_receipt_chain([source, result.receipt], result.receipt_id)
        verify_capture_versions(source, result.receipt)
        # A single run sets up each host exactly once, before reading the first row.
        scope = tuple((r["version"], r["request_id"], r["guidance_id"], r["terms"],
                       r.get("module_prompt_id"), r.get("module_preview_id")) for r in (source, result.receipt))
        if producer_scope is not None and scope != producer_scope:
            raise ValueError("Different host versions or prompt settings within the capture batch")
        producer_scope = scope
        output = result.checked_output("quant")
        metadata = output.get("metadata")
        capture = output.get("raw_capture_id")
        if (output.get("evidence_id") != identity or not isinstance(metadata, dict)
                or result.receipt["evidence_ids"] != [identity, capture]
                or source["evidence_ids"] != [capture, metadata.get("checksum")]):
            raise ValueError("Capture batch result differs from its evidence or source")
        if expected is not None:
            receipt = source if expected["domain"] == "collection" else result.receipt
            if any(receipt.get(key) != value for key, value in expected.items()):
                raise ValueError("Every batch receipt must match the same reviewed prompt and preview")
        tips.append(result.receipt_id)
    return fingerprint({"contract": "palamedes-capture-batch/1", "evidence_ids": batch.evidence_ids,
                        "quant_receipt_ids": tips})


def capture_batch_id(batch: CaptureBatch) -> str:
    """Check both receipts and each Quant output. Retain the ID at the trusted producer."""
    return _check_capture_batch(deepcopy(batch))


def summarize_capture_review(
    module, metered: MeteredReview, batch: CaptureBatch, *, expected_batch_id: str, expected_usage_id: str,
) -> dict:
    """Count one host's review once, across all results and repeated submissions.

    The batch retains source receipts but no private collection outputs. An ID
    confirms a saved batch, not the host's current file access or source license.
    """
    if module.domain not in ("collection", "quant"):
        raise ValueError("Expected a collection or Quant capture module")
    saved = deepcopy(metered)
    summary = summarize_metered_review(module, saved, expected_usage_id=expected_usage_id)
    expected = _review_receipt_fields(module, saved.review.request, saved.review.packet)
    expected["module_preview_id"] = saved.usage["module_preview_id"]
    snapshot = deepcopy(batch)
    if _check_capture_batch(snapshot, expected) != expected_batch_id:
        raise ValueError("Capture batch differs from the trusted ID")
    return dict(summary, outcome_checked=module.domain == "quant", batch_id_checked=True,
                submissions=len(snapshot.evidence_ids), unique_results=len(snapshot.by_evidence),
                receipts_checked=len(snapshot.by_evidence))
