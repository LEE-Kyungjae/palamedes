"""Private, optional usage records for module reviews. Keep them off the capture wire."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import re
from typing import Callable, Mapping, Optional, Union
from uuid import uuid4

from palamedes_observe import fingerprint

from .expert_prompt import SelectionContext
from .expert_review import ModuleReview, _snapshot, prepare_module_prompt
from .recording import Recorder, require_recorder
from .review_summary import _call_summary, _has_partial_tokens, _usage_fields, summarize_module_prompt

_USAGE = "palamedes-review-usage/1"
_SAVED = "palamedes-review-usage-checkpoint/1"
_PARTIAL_USAGE = "palamedes-review-usage/2"
_PARTIAL_SAVED = "palamedes-review-usage-checkpoint/2"


@dataclass(frozen=True, repr=False)
class ReviewResponse:
    """Return a stage response and optional provider counts in separate fields."""

    output: dict
    usage: Optional[Mapping[str, object]] = None


@dataclass(frozen=True, repr=False)
class MeteredReview:
    """Pass only review to a host adapter. Retain usage and its trusted ID locally."""

    review: ModuleReview
    usage: dict


def _review_contract(rows, *, checkpoint=False):
    # Prefixes that contain only complete or unknown counts stay readable by v1.
    if any(map(_has_partial_tokens, rows)):
        return _PARTIAL_SAVED if checkpoint else _PARTIAL_USAGE
    return _SAVED if checkpoint else _USAGE


def _validated_rows(rows, stages, reused, contract, *, checkpoint=False):
    if not isinstance(rows, list) or len(rows) != len(stages):
        raise ValueError("Review usage does not cover the expected stages")
    seen = set()
    for index, (row, stage) in enumerate(zip(rows, stages)):
        # Check the canonical field set as well as the fingerprint. A partial
        # row carries exactly one valid side and cannot also carry a total.
        if (not isinstance(row, dict) or set(row) != {"stage", "invocation_id", *_usage_fields(row)}
                or row["stage"] != stage):
            raise ValueError("Unexpected review usage stage")
        total = row["total_tokens"]
        if total is not None and (type(total) is not int or total < 0):
            raise ValueError("Invalid review token count")
        identity = row["invocation_id"]
        if identity is None:
            # Only a prefix imported from a native checkpoint lacks invocation IDs.
            if index >= reused or total is not None or _has_partial_tokens(row) or seen:
                raise ValueError("Missing review invocation ID")
        elif (not isinstance(identity, str) or not re.fullmatch(r"[0-9a-f]{32}", identity)
              or identity in seen):
            raise ValueError("Invalid or duplicate review invocation ID")
        else:
            seen.add(identity)
    if contract != _review_contract(rows, checkpoint=checkpoint):
        raise ValueError("Review usage fields do not match the contract version")
    return rows


def _read_resume(preview, resume, expected_resume_id):
    if resume is None:
        if "review_resume" in preview or expected_resume_id is not None:
            raise ValueError("Missing review checkpoint")
        return None, []
    saved = _snapshot(resume)
    policy = preview.get("review_resume")
    if (not isinstance(saved, dict) or not isinstance(policy, dict)
            or not isinstance(policy.get("reused_stages"), list)):
        raise ValueError("Resume requires an approved checkpoint preview")
    stages = policy["reused_stages"]
    if saved.get("contract") in (_SAVED, _PARTIAL_SAVED):
        if (set(saved) != {"contract", "checkpoint", "calls"} or not isinstance(saved["checkpoint"], dict)
                or fingerprint(saved) != expected_resume_id):
            raise ValueError("Usage checkpoint does not match the trusted ID")
        rows = _validated_rows(saved["calls"], stages, len(stages), saved["contract"], checkpoint=True)
        return saved["checkpoint"], rows
    if expected_resume_id is not None:
        raise ValueError("Expected a usage checkpoint")
    # prepare_module_prompt verifies the native checkpoint against the pinned preview.
    return saved, [dict(stage=stage, invocation_id=None, total_tokens=None) for stage in stages]


def prepare_metered_review(
    module, request: str, invoke: Callable[[str, dict], Union[dict, ReviewResponse]], *,
    expected_preview: dict, selection: SelectionContext = SelectionContext(),
    checkpoint: Optional[Recorder] = None, resume: Optional[dict] = None,
    expected_resume_id: Optional[str] = None, reserve_attempt: Optional[Recorder] = None,
) -> MeteredReview:
    """Only completed stages enter usage. reserve_attempt also sees unsuccessful attempts.

    A private checkpoint includes the native checkpoint and the usage prefix. Save
    its fingerprint independently for resumption. Native checkpoints alone can be
    reused with unknown usage. Both require a preview made with the native prefix.
    """
    preview = _snapshot(expected_preview)
    if (not isinstance(preview, dict) or not isinstance(preview.get("calls"), dict)
            or not preview.get("depth") or not preview.get("review_stages")):
        raise ValueError("Expected a preview with review stages")
    if checkpoint is not None:
        require_recorder(checkpoint, "checkpoint")
    native, rows = _read_resume(preview, resume, expected_resume_id)

    def invoke_metered(stage, inputs):
        result = invoke(stage, inputs)
        usage = None
        if isinstance(result, ReviewResponse):
            usage = result.usage
            result = result.output
        rows.append(dict(stage=stage, invocation_id=uuid4().hex, **_usage_fields(usage)))
        return result

    def record_usage(state):
        return checkpoint(dict(contract=_review_contract(rows, checkpoint=True), checkpoint=state, calls=deepcopy(rows)))

    budget = preview["calls"]
    packet = prepare_module_prompt(
        module, request, invoke_metered, depth=preview["depth"], selection=selection,
        reserved_calls=budget.get("reserved"), max_calls=budget.get("max_calls"),
        term_limit=preview.get("term_limit"), diagnostic=preview.get("diagnostic", False),
        full=preview.get("full", False), expected_preview=preview, resume=native,
        checkpoint=record_usage if checkpoint is not None else None, reserve_attempt=reserve_attempt,
    )
    if packet is None:
        raise ValueError("Missing reviewed prompt")
    usage = dict(contract=_review_contract(rows), module_prompt_id=fingerprint(packet),
                 module_preview_id=fingerprint(preview), calls=rows)
    return MeteredReview(ModuleReview(request, packet, preview, selection), usage)


def summarize_metered_review(
    module, metered: MeteredReview, *, expected_usage_id: str, outcome=None,
) -> dict:
    """Check the host's usage ID and replay the reviewed prompt, optionally against an outcome."""
    if not isinstance(metered, MeteredReview) or not isinstance(metered.review, ModuleReview):
        raise ValueError("Expected a metered module review")
    review = metered.review
    usage = _snapshot(metered.usage)
    preview = _snapshot(review.expected_preview)
    packet = _snapshot(review.packet)
    if (not isinstance(preview, dict) or not isinstance(usage, dict)
            or set(usage) != {"contract", "module_prompt_id", "module_preview_id", "calls"}
            or usage["contract"] not in (_USAGE, _PARTIAL_USAGE) or fingerprint(usage) != expected_usage_id
            or usage["module_prompt_id"] != fingerprint(packet)
            or usage["module_preview_id"] != fingerprint(preview)):
        raise ValueError("Review usage does not match the trusted ID, prompt or preview")
    summary = summarize_module_prompt(module, review.request, packet, selection=review.selection,
                                      expected_preview=preview, outcome=outcome)
    reused = len(preview.get("review_resume", {}).get("reused_stages", []))
    rows = _validated_rows(usage["calls"], summary["review_stages"], reused, usage["contract"])
    return dict(
        summary, usage_id_checked=True, requested_depth=preview["depth"], max_calls=preview["calls"]["max_calls"],
        **_call_summary(summary["review_stages"], rows, reused),
    )
