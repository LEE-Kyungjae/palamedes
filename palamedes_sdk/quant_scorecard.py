"""Audit a bounded set of prediction decisions against a host-owned investment ledger."""

from __future__ import annotations

from collections import defaultdict
from math import fsum
from typing import Callable, Optional

from palamedes_observe import fingerprint

from .evidence_modules import _instant
from .expert_domains import QUANT
from .modules import Module, Outcome, run_module
from .quant_ledger import verified_events
from .quant_predictions import _check_score, _forecast, _label, _scenario_probabilities


_HYPOTHESIS = "hypothesis.activated"
_DECISION = "decision.proposed"
_COMMITMENT = "prediction.commitment_registered"
_OUTCOME = "outcome.recorded"
_EVALUATION = "prediction.evaluated"
_MIRROR = "prediction.copper_evaluated"


def _one(group, kind):
    rows = group.get(kind, ())
    if len(rows) > 1:
        raise ValueError(f"Ambiguous {kind} for one decision")
    return rows[0] if rows else None


def _verify_evaluation_ids(groups, evaluations, limit):
    """An incorrect decision ID must not hide the evaluation of a selected outcome."""
    outcomes = {e.record_id: key for key, group in groups.items() for e in group.get(_OUTCOME, ())}
    commitments = {e.record_id: key for key, group in groups.items() for e in group.get(_COMMITMENT, ())}
    selected = {e.record_id for e in evaluations if e.payload.get("decision_id") in groups}
    for event in evaluations:
        data = event.payload
        key = data.get("decision_id")
        links = (outcomes.get(event.record_id[5:]) if event.record_id.startswith("eval_") else None,
                 outcomes.get(data.get("outcome_id")), commitments.get(data.get("commitment_id")))
        if event.record_id not in selected and not any(links):
            continue
        if "evaluated_at" in data and _instant(_label(data, "evaluated_at")) > limit:
            continue
        if (key not in groups or any(owner != key for owner in links if owner is not None)
                or data.get("evaluation_id", event.record_id) != event.record_id):
            raise ValueError("Evaluation identifiers disagree")
        groups[key][event.event_type].append(event)


def _ledger_scope(ledger, inputs):
    ids = inputs.get("decision_ids")
    if (set(inputs) != {"decision_ids", "cutoff"} or not isinstance(ids, (list, tuple)) or not ids
            or any(not isinstance(i, str) or not i or i.strip() != i for i in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("Provide distinct decision IDs and one cutoff")
    limit = _instant(inputs["cutoff"])
    groups = {key: defaultdict(list) for key in ids}
    hypotheses = {}
    evaluations = []
    for event in verified_events(ledger):
        kind = event.event_type
        if kind not in (_HYPOTHESIS, _DECISION, _COMMITMENT, _OUTCOME, _EVALUATION, _MIRROR):
            continue
        if _instant(event.recorded_at) > limit:
            continue
        if kind == _HYPOTHESIS:
            hypotheses[event.record_id] = event
            continue
        if kind in (_EVALUATION, _MIRROR):
            evaluations.append(event)
            continue
        data = event.payload
        key = data.get("decision_id")
        if kind == _DECISION and event.record_id != key and (event.record_id in groups or key in groups):
            raise ValueError("Decision record ID mismatch")
        if key not in groups:
            continue
        if kind == _COMMITMENT and _instant(_label(data, "committed_at")) > limit:
            continue
        groups[key][kind].append(event)
    _verify_evaluation_ids(groups, evaluations, limit)
    return groups, hypotheses, limit


def _decision(group, hypotheses, limit):
    decision = _one(group, _DECISION)
    if decision is None:
        raise ValueError("Decision unavailable at cutoff")
    key = _label(decision.payload, "hypothesis_id")
    hypothesis = hypotheses.get(key)
    as_of = _instant(_label(decision.payload, "as_of"))
    if (hypothesis is None or hypothesis.sequence >= decision.sequence or as_of > limit
            or _instant(_label(hypothesis.payload, "created_at")) > limit
            or hypothesis.payload.get("hypothesis_id") != key or hypothesis.payload.get("status") != "active"
            or _label(decision.payload, "ledger_fingerprint") != decision.previous_hash):
        raise ValueError("Unlinked or unavailable decision and hypothesis")
    return hypothesis, decision, as_of


def _check_commitment(commitment, hypothesis, decision, as_of, probabilities):
    data = commitment.payload
    if (commitment.sequence <= decision.sequence or commitment.record_id != _label(data, "commitment_id")
            or data.get("hypothesis_id") != hypothesis.record_id
            or _instant(_label(data, "forecast_as_of")) != as_of
            or _instant(_label(data, "committed_at")) < as_of):
        raise ValueError("Unlinked forecast commitment")
    # The host evaluates the hypothesis and classifies the result using the commitment.
    if _scenario_probabilities(data.get("scenarios")) != probabilities:
        raise ValueError("Commitment and hypothesis probabilities differ")


def _lifecycle(group, decision, as_of, commitment, limit):
    """Allow pending observations to precede one terminal outcome per decision."""
    outcome = None
    later = set()
    for event in group.get(_OUTCOME, ()):
        data = event.payload
        measured = _instant(_label(data, "measured_at"))
        if measured > limit:
            later.add(event.record_id)
            continue
        if (event.sequence <= decision.sequence or measured < as_of
                or event.record_id != _label(data, "outcome_id")
                or data.get("status") not in ("pending", "cancelled", "unable", "evaluated")):
            raise ValueError("Invalid linked outcome")
        if outcome and outcome.payload["status"] != "pending":
            raise ValueError("Ambiguous outcomes for one decision")
        outcome = event

    evaluation = _one(group, _EVALUATION)
    mirror = _one(group, _MIRROR)
    # A copper evaluation is also written to a second stream under the same ID.
    if mirror and (not evaluation or not commitment or mirror.record_id != evaluation.record_id
                   or fingerprint(mirror.payload) != fingerprint(evaluation.payload)):
        raise ValueError("Unmatched or conflicting evaluation copy")
    if not evaluation:
        return outcome, None
    data = evaluation.payload
    if commitment:
        outcome_id = _label(data, "outcome_id")
        evaluated = _instant(_label(data, "evaluated_at"))
        if (data.get("commitment_id") != commitment.record_id or evaluation.record_id != _label(data, "evaluation_id")
                or evaluated < _instant(_label(commitment.payload, "earliest_evaluation_at"))):
            raise ValueError("Invalid or premature commitment evaluation")
    else:
        # InvestmentService.evaluate_outcome stores the outcome ID in the event key.
        if not evaluation.record_id.startswith("eval_") or "commitment_id" in data:
            raise ValueError("Unknown evaluation link")
        outcome_id = evaluation.record_id[len("eval_"):]
        if data.get("outcome_id", outcome_id) != outcome_id:
            raise ValueError("Conflicting outcome ID")
    if outcome_id in later:
        return outcome, None
    if (not outcome or outcome.record_id != outcome_id or outcome.sequence >= evaluation.sequence
            or outcome.payload["status"] != "evaluated"):
        raise ValueError("Evaluation requires a matching completed outcome")
    if commitment and (commitment.sequence >= outcome.sequence
                       or not _instant(commitment.payload["committed_at"])
                       <= _instant(outcome.payload["measured_at"]) <= evaluated):
        raise ValueError("Outcome falls outside the commitment period")
    return outcome, evaluation


def _decision_row(group, hypotheses, limit):
    hypothesis, decision, as_of = _decision(group, hypotheses, limit)
    commitment = _one(group, _COMMITMENT)
    outcome, evaluation = _lifecycle(group, decision, as_of, commitment, limit)
    probabilities, row = _forecast({"hypothesis": hypothesis.payload, "decision": decision.payload,
                                    "evaluation": evaluation.payload if evaluation else None})
    if commitment:
        _check_commitment(commitment, hypothesis, decision, as_of, probabilities)
    if outcome and outcome.payload["status"] in ("cancelled", "unable"):
        row["status"] = outcome.payload["status"]
    sources = [e for e in (hypothesis, decision, commitment, outcome, evaluation) if e is not None]
    row.update(
        forecast_as_of=decision.payload["as_of"],
        decision_recorded_at=decision.recorded_at,
        commitment_id=commitment.record_id if commitment else None,
        committed_at=commitment.payload["committed_at"] if commitment else None,
        outcome_id=outcome.record_id if outcome else None,
        measured_at=outcome.payload["measured_at"] if outcome else None,
        evaluation_id=evaluation.record_id if evaluation else None,
        evaluation_recorded_at=evaluation.recorded_at if evaluation else None,
        source_records_id=fingerprint([event.event_hash for event in sources]),
    )
    return row, probabilities, [event.record_id for event in sources]


def _scorecard(ledger, inputs, scorer=None):
    groups, hypotheses, limit = _ledger_scope(ledger, inputs)
    predictions = [_decision_row(group, hypotheses, limit) for group in groups.values()]
    rows, ids, losses = [], {}, []
    for row, probabilities, sources in predictions:
        if row["status"] == "resolved":
            if scorer is not None:
                value = scorer(probabilities, row["realized_scenario"])
                _check_score(value, row["brier_score"], "host")
            losses.append(row["brier_score"])
        rows.append(row)
        ids.update(dict.fromkeys(sources))
    counts = {key: sum(row["status"] == key for row in rows)
              for key in ("pending", "resolved", "cancelled", "unable")}
    report = {"cutoff": inputs["cutoff"], "forecasts": rows, "counts": counts, "scale": rows[0]["scale"],
              "mean_brier_score": fsum(losses) / len(losses) if losses else None}
    return report, tuple(ids)


def _scorecard_module(ledger, scorer):
    def execute(inputs, guidance):
        return _scorecard(ledger, inputs, scorer)[0]

    def verify(inputs, output):
        # Reload without the external scorer. Reject a change to selected records,
        # while letting the host append unrelated observations or later results.
        expected, evidence_ids = _scorecard(ledger, inputs)
        if fingerprint(output) != fingerprint(expected):
            raise ValueError("Prediction records changed during scoring")
        return evidence_ids

    return Module("quant", "prediction-scorecard/1", QUANT, execute, verify)


def prediction_scorecard_module(ledger, score_scenarios: Callable[[dict[str, float], str], float]) -> Module:
    """Audit explicit decision_ids at a cutoff. Only resolved decisions enter the mean."""
    if not callable(score_scenarios):
        raise TypeError("Expected a scenario scorer")
    return _scorecard_module(ledger, score_scenarios)


def verify_prediction_scorecard(result: Outcome, ledger, request: str, inputs: dict, *,
                                prepared_prompt: Optional[dict] = None, enabled: bool = True) -> None:
    """Recompute a saved scorecard from the ledger without invoking a scorer or model."""
    result.checked_output("quant")
    replay = run_module(_scorecard_module(ledger, None), request, inputs, record=lambda _: None,
                        prepared_prompt=prepared_prompt, enabled=enabled)
    if result.receipt_id != replay.receipt_id:
        raise ValueError("Prediction scorecard does not match this request, ledger and cutoff")
