"""Offline summaries of verified prompt reviews. Never include provider prose or source observations."""

from __future__ import annotations

from copy import deepcopy
from typing import Optional

from .expert_prompt import SelectionContext
from .expert_review import verify_module_prompt
from .token_usage import normalize_token_usage, summarize_token_usage


def _summary(domain, version, candidates, applied, stages, review):
    """Use the replayed order. JSON writers can sort D6b before the repair at D7."""
    selected = [item["term"] for item in applied.get("techniques", ())]
    checks = {}
    for candidate, evaluation in review.get("candidates", {}).items():
        verdict = stages[evaluation["review"]]
        checks[candidate] = {
            "review": evaluation["review"],
            "provider_passed": verdict["pass"],
            "issue_count": len(verdict["issues"]),
            "missing_terms": list(evaluation["missing_terms"]),
        }
    return {
        "contract": "palamedes-review-summary/1", "domain": domain, "module_version": version,
        "reviewed": bool(stages), "depth": review.get("depth"), "diagnostic": review.get("diagnostic", False),
        **({"full": True} if review.get("full") else {}),
        "candidate_terms": list(candidates), "selected_terms": selected,
        "omitted_terms": [term for term in candidates if term not in selected],
        "review_stages": [call["stage"] for call in review.get("calls", ())],
        "candidates": checks, "selected_stage": review.get("selected"),
        "execution_authority_issued": False,
    }


def summarize_module_prompt(
    module, request: str, packet: dict, *, selection: SelectionContext = SelectionContext(), outcome=None,
    expected_preview: Optional[dict] = None,
) -> dict:
    """Replay a module prompt and optionally check which result used it.

    Generic review packets record the protocol steps. They do not record provider usage or retries.
    """
    saved = deepcopy(packet)
    applied = verify_module_prompt(module, request, saved, selection=selection, outcome=outcome,
                                   expected_preview=expected_preview)
    candidates = [item["term"] for item in saved["guidance"]["techniques"]]
    summary = _summary(module.domain, module.version, candidates, applied, saved["stages"], saved["review"])
    if expected_preview is not None:
        summary["preview_checked"] = True
    return dict(summary, outcome_checked=outcome is not None)


def _token_counts(totals):
    known = [amount for amount in totals if amount is not None]
    subtotal = sum(known) if known or not totals else None
    return {
        "calls": len(totals), "unreported_calls": len(totals) - len(known),
        "known_tokens": subtotal, "total_tokens": subtotal if len(known) == len(totals) else None,
    }


def _usage_fields(report):
    """A total is sufficient unless only one side of the call was reported."""
    counts = normalize_token_usage(report)
    total = counts.get("total_tokens")
    fields = {"total_tokens": total}
    if total is None:
        for key in ("input_tokens", "output_tokens"):
            if key in counts:
                fields[key] = counts[key]
    return fields


def _has_partial_tokens(row):
    return "input_tokens" in row or "output_tokens" in row


def _token_bounds(rows):
    counts = summarize_token_usage(rows)
    partial = sum(_has_partial_tokens(row) for row in rows)
    return {
        "lower_bound_tokens": counts["known_tokens"], "partial_calls": partial,
        "missing_calls": counts["incomplete_token_calls"] - partial,
    }


def _call_summary(stages, reports, reused):
    # Keep the original subtotals for callers that only count complete calls.
    rows = [_usage_fields(report) for report in reports]
    totals = [row["total_tokens"] for row in rows]
    result = {
        "calls": [dict(stage=stage, reused=i < reused, total_tokens=totals[i]) for i, stage in enumerate(stages)],
        "new": _token_counts(totals[reused:]), "reused": _token_counts(totals[:reused]),
    }
    if any(map(_has_partial_tokens, rows)):
        result["token_bounds"] = {"new": _token_bounds(rows[reused:]), "reused": _token_bounds(rows[:reused])}
    return result


def _planning_review_summary(generation, receipt, review):
    """Only called after the planning verifier has checked the result and usage records."""
    applied = generation.get("expert_prompt", {})
    stages = generation.get("expert_stages", {})
    summary = _summary("planning", receipt["version"], receipt["terms"], applied, stages, review)
    if "planning_inputs" in generation:
        settings = generation["planning_inputs"]
        summary.update(requested_depth=settings["expert_depth"], max_calls=settings["max_calls"])
    names = [*summary["review_stages"], "draft", "revision"]
    reports = generation["provider_usage"]
    reused = generation.get("review_resume", {}).get("reused_calls", 0)
    if len(names) != len(reports):
        raise ValueError("Planning usage differs from the reviewed stages")
    return dict(
        summary, stage_fingerprints_checked=bool(stages and "expert_review" in generation),
        **_call_summary(names, reports, reused),
    )
