"""Pass a capture reference between trusted hosts without serializing the row into the message."""

from __future__ import annotations

from copy import deepcopy
from typing import Callable, Optional

from palamedes_observe import fingerprint

from .evidence_modules import _check_quant_row, _collect_capture, _collection_step, _convert_capture, _quant_step
from .expert_review import ModuleReview
from .modules import Outcome, _check_data, _fingerprint_id
from .recording import Recorder, confirm_recorded, require_recorder


CONTRACT = "palamedes-capture-reference/1"


def _reference_id(source, row):
    _check_data(row)
    return fingerprint({"contract": CONTRACT, "receipt_id": source.receipt_id, "row": row})


def capture_for_quant(
    capture: dict, artifact: dict, row: dict, *, verify_link: Callable, record: Recorder,
    store: Callable[[str, Outcome, dict], Optional[bool]], capture_record=None,
    collection_review: Optional[ModuleReview] = None,
) -> dict:
    """Verify the link and save the private source and row in the collection host.

    The store confirms acceptance with None or True. Hosts own retention and access control.
    The reference grants no rights and says nothing about a particular decision cutoff.
    """
    require_recorder(store, "private capture")
    collect = _collection_step(verify_link, collection_review)
    snapshot = deepcopy(row)
    source = _collect_capture(capture, artifact, capture_record, collect, record)
    identity = _reference_id(source, snapshot)
    _check_quant_row(source.output, snapshot)
    confirm_recorded(store(identity, source, snapshot), "Capture store")
    return {"contract": CONTRACT, "reference_id": identity}


def quant_from_reference(
    reference: dict, *, resolve: Callable[[str], tuple[Outcome, dict]], cutoff: str,
    from_capture: Callable, record: Recorder, use=None, require_entitlement=None, stored_artifact=None,
    quant_review: Optional[ModuleReview] = None,
) -> tuple[Outcome, dict]:
    """Resolve an authorized source and recheck the row for this use. Return the result and its parent receipt."""
    require_recorder(record)
    if not callable(resolve):
        raise TypeError("A capture resolver is required")
    if (not isinstance(reference, dict) or set(reference) != {"contract", "reference_id"}
            or reference["contract"] != CONTRACT or not _fingerprint_id(reference["reference_id"])):
        raise ValueError("Invalid capture reference")
    identity = reference["reference_id"]
    convert = _quant_step(from_capture, require_entitlement, stored_artifact, quant_review)
    use = deepcopy(use)
    resolved = resolve(identity)
    if (not isinstance(resolved, tuple) or len(resolved) != 2
            or not isinstance(resolved[0], Outcome) or not isinstance(resolved[1], dict)):
        raise ValueError("Expected a collection outcome and a row")
    source, row = deepcopy(resolved)
    if _reference_id(source, row) != identity:
        raise ValueError("Resolved capture differs from its reference")
    result = _convert_capture(source, row, cutoff=cutoff, convert=convert, record=record, use=use)
    return result, source.receipt
