"""Read-only checks for a Quant host's frozen scenario forecasts."""

from __future__ import annotations

from math import fsum, isclose
from typing import Callable

from palamedes_observe import fingerprint

from .expert_domains import QUANT
from .modules import Module


def _label(record, key):
    value = record.get(key) if isinstance(record, dict) else None
    if not isinstance(value, str) or not value or value.strip() != value:
        raise ValueError(f"Missing or ambiguous {key}")
    return value


def _check_score(value, expected, origin):
    # No absolute tolerance. Even a small loss halved by a binary scorer must fail.
    if (type(value) not in (int, float) or not 0 <= value <= 2
            or not isclose(value, expected, rel_tol=1e-12, abs_tol=0.0)):
        raise ValueError(f"Invalid {origin} scenario Brier score")


def _scenario_probabilities(scenarios):
    if not isinstance(scenarios, (list, tuple)) or len(scenarios) < 2:
        raise ValueError("Expected at least two frozen scenarios")
    probabilities = {}
    for item in scenarios:
        name = _label(item, "name")
        if name in probabilities:
            raise ValueError("Duplicate scenario name")
        value = item.get("probability")
        if type(value) not in (int, float) or not 0 <= value <= 1:
            raise ValueError("Invalid scenario probability")
        probabilities[name] = float(value)
    if not isclose(fsum(probabilities.values()), 1.0, abs_tol=1e-6):
        raise ValueError("Scenario probabilities must sum to one")
    return probabilities


def _forecast(inputs):
    if set(inputs) != {"hypothesis", "decision", "evaluation"}:
        raise ValueError("Provide a hypothesis, decision and explicit evaluation or null")
    hypothesis, decision, evaluation = (inputs[key] for key in ("hypothesis", "decision", "evaluation"))
    hypothesis_id = _label(hypothesis, "hypothesis_id")
    decision_id = _label(decision, "decision_id")
    if _label(decision, "hypothesis_id") != hypothesis_id:
        raise ValueError("Decision belongs to a different hypothesis")

    probabilities = _scenario_probabilities(hypothesis.get("scenarios"))
    realized = expected = None
    if evaluation is not None:
        if (_label(evaluation, "hypothesis_id") != hypothesis_id
                or _label(evaluation, "decision_id") != decision_id):
            raise ValueError("Evaluation belongs to a different forecast")
        realized = _label(evaluation, "realized_scenario")
        if realized not in probabilities:
            raise ValueError("Unknown realized scenario")
        expected = fsum((p - int(label == realized)) ** 2 for label, p in probabilities.items())
        _check_score(evaluation.get("brier_score"), expected, "recorded")
    report = {
        "hypothesis_id": hypothesis_id,
        "decision_id": decision_id,
        "status": "pending" if evaluation is None else "resolved",
        "scenario_count": len(probabilities),
        "realized_scenario": realized,
        "scale": "sum_of_squared_errors_0_to_2",
        "brier_score": expected,
    }
    return probabilities, report


def scenario_score_module(score_scenarios: Callable[[dict[str, float], str], float]) -> Module:
    """Check one recorded evaluation against both the host scorer and a full, unscaled sum.

    The trusted host supplies the linked records. This checks score consistency only.
    Neither pending nor resolved scores are eligible for export as source observations.
    """
    if not callable(score_scenarios):
        raise TypeError("Expected a scenario scorer")

    def execute(inputs, guidance):
        probabilities, report = _forecast(inputs)
        if report["status"] == "resolved":
            value = score_scenarios(probabilities, report["realized_scenario"])
            _check_score(value, report["brier_score"], "host")
        return report

    def verify(inputs, report):
        _, expected = _forecast(inputs)
        if fingerprint(report) != fingerprint(expected):
            raise ValueError("Changed scenario report")
        return expected["hypothesis_id"], expected["decision_id"]

    return Module("quant", "scenario-score/1", QUANT, execute, verify)
