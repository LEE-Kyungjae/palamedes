"""Opt-in transfer of a replayed Quant calculation, separate from its two citations."""

from __future__ import annotations

import json
from typing import Iterable

from palamedes_observe import fingerprint

from .modules import ObservationSet, Outcome
from .planning_checks import MAX_PLANNING_CONTEXT_CHARS
from .quant_research import MetricSample, comparison_observations


def verify_comparison_evidence(
    result: Outcome, samples: Iterable[MetricSample], *, evidence: ObservationSet, **query,
) -> None:
    """Replay once and check both projections, including order and ancestry."""
    if not isinstance(evidence, ObservationSet):
        raise ValueError("Expected a pair of Quant observations")
    pair = comparison_observations(result, samples, **query)
    if fingerprint(evidence.to_dict()) != fingerprint(pair.to_dict()):
        raise ValueError("Evidence differs from the selected observations")


def comparison_context(
    result: Outcome, samples: Iterable[MetricSample], *, evidence: ObservationSet, **query,
) -> str:
    """Build the complete Planning context only if sharing the measurements is permitted.

    Passing this text as context binds the comparison receipt to the plan. The
    evidence argument remains the sole source of citable observations.
    """
    verify_comparison_evidence(result, samples, evidence=evidence, **query)
    report = result.checked_output("quant")
    if not isinstance(report["currency"], str):
        raise ValueError("Expected a currency string on the measurement")
    # Explicitly project values. Never copy the sample, capture or source metadata.
    data = {
        "contract": "palamedes-quant-context/1",
        "comparison_receipt_id": result.receipt_id,
        "metric": report["metric"], "subject": report["subject"], "cutoff": report["cutoff"],
        "unit": report["unit"], "currency": report["currency"],
        "calculation": {
            "method": "current - baseline",
            "difference": report["difference"], "direction": report["direction"],
        },
        "limitations": report["limitations"], "execution_authority_issued": False,
    }
    for key in ("baseline", "current"):
        row = report[key]
        data[key] = {"evidence_id": row["evidence_id"], "event_time": row["event_time"],
                     "value": str(row["value"])}
    text = json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    if len(text) > MAX_PLANNING_CONTEXT_CHARS:
        raise ValueError("Quant comparison would be truncated in Planning context")
    return text
