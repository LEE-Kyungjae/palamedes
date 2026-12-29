"""Point-in-time checks for forecast scoring, duplicate host streams and receipt replay."""

import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

from palamedes_observe import fingerprint
from palamedes_sdk.expert_review import prepare_module_prompt, verify_module_prompt
from palamedes_sdk.modules import Outcome, run_module
from palamedes_sdk.quant_scorecard import prediction_scorecard_module, verify_prediction_scorecard
from test_review_term_limit import NarrowingProvider


DAY = "2026-01-01T00:00:00Z"
END = "2026-01-02T00:00:00Z"
AFTER = "2026-01-02T00:00:00.000000001Z"
TEXT = "판단 시점에 맞춰 시나리오별 확률을 검증해"
QUERY = {"decision_ids": ["d"], "cutoff": END}


class Ledger:
    def __init__(self, commitment=False):
        self.log = []
        self.scenarios = [{"name": "base", "probability": 0.6}, {"name": "other", "probability": 0.4}]
        self.h = self.add("hypothesis.activated", "h", DAY, hypothesis_id="h", created_at=DAY,
                          status="active", scenarios=self.scenarios, claim="host private claim")
        self.d = self.add("decision.proposed", "d", DAY, hypothesis_id="h", decision_id="d",
                          as_of=DAY, ledger_fingerprint=self.h.event_hash)
        if commitment:
            self.c = self.add("prediction.commitment_registered", "c", DAY, hypothesis_id="h", decision_id="d",
                              commitment_id="c", forecast_as_of=DAY, committed_at=DAY,
                              earliest_evaluation_at=END, scenarios=list(reversed(deepcopy(self.scenarios))))

    def add(self, kind, key, at, **data):
        record = SimpleNamespace(event_type=kind, record_id=key, recorded_at=at, payload=data,
                                 previous_hash=self.log[-1].event_hash if self.log else "start",
                                 event_hash=fingerprint([kind, key, at, data]), sequence=len(self.log) + 1)
        self.log.append(record)
        return record

    def resolve(self, at=END, *, commitment=False):
        self.o = self.add("outcome.recorded", "o", at, outcome_id="o", measured_at=END,
                          decision_id="d", status="evaluated")
        data = dict(hypothesis_id="h", decision_id="d", realized_scenario="base", brier_score=0.32)
        if commitment:
            data.update(commitment_id="c", evaluation_id="e", outcome_id="o", evaluated_at=END)
        self.e = self.add("prediction.evaluated", "e" if commitment else "eval_o", at, **data)
        if commitment:
            self.copy = self.add("prediction.copper_evaluated", "e", at, **data)

    def events(self):
        return self.log

    def verify(self):
        return dict(valid=True, events=len(self.log), fingerprint=self.log[-1].event_hash)


class ScorecardTests(unittest.TestCase):
    def setUp(self):
        self.scorer = Mock(return_value=0.32)
        self.receipts = []

    def audit(self, ledger, query=QUERY, **options):
        return run_module(prediction_scorecard_module(ledger, self.scorer), TEXT, query,
                          record=self.receipts.append, **options)

    def test_no_future_data_or_extra_records_in_earlier_result(self):
        ledger = Ledger()
        early = self.audit(ledger)
        ledger.resolve(AFTER)
        ledger.add("outcome.recorded", "other", END, decision_id="other", notes="unrelated")
        self.assertEqual(self.audit(ledger), early)
        self.scorer.assert_not_called()
        self.assertIsNone(early.output["mean_brier_score"])
        self.assertIsNone(early.output["forecasts"][0]["outcome_id"])
        self.assertEqual(early.receipt["evidence_ids"], ["h", "d"])
        query = dict(QUERY, cutoff="2026-01-02T09:00:00.000000001+09:00")
        result = self.audit(ledger, query)
        self.assertAlmostEqual(result.output["mean_brier_score"], 0.32)
        self.assertEqual(result.receipt["evidence_ids"], ["h", "d", "o", "eval_o"])
        self.assertNotIn("private claim", str(result))
        self.assertNotIn("unrelated", str(result))
        self.assertFalse(result.receipt["execution_authority_issued"])
        with self.assertRaises(ValueError):
            result.checked_observation()
        verify_prediction_scorecard(result, ledger, TEXT, query)
        with self.assertRaises(ValueError):
            verify_prediction_scorecard(result, ledger, TEXT, QUERY)
        self.scorer.assert_called_once()

    def test_semantic_times_are_checked_independently_of_record_times(self):
        ledger = Ledger()
        ledger.resolve()
        ledger.o.payload["measured_at"] = AFTER
        self.assertEqual(self.audit(ledger).output["counts"]["pending"], 1)
        ledger.o.payload["measured_at"] = END
        ledger.e.payload["evaluated_at"] = AFTER
        self.assertEqual(self.audit(ledger).output["counts"]["pending"], 1)
        self.scorer.assert_not_called()
        self.assertEqual(self.audit(ledger, dict(QUERY, cutoff=AFTER)).output["counts"]["resolved"], 1)

    def test_mirrored_evaluation_is_scored_once_and_replays_with_review(self):
        ledger = Ledger(commitment=True)
        ledger.resolve(commitment=True)
        module = prediction_scorecard_module(ledger, self.scorer)
        provider = NarrowingProvider(choice={"terms": ["Brier Score"]})
        packet = prepare_module_prompt(module, TEXT, provider, depth=2, max_calls=5, term_limit=1)
        self.scorer.assert_not_called()
        result = self.audit(ledger, prepared_prompt=packet)
        self.assertEqual(result.receipt["evidence_ids"], ["h", "d", "c", "o", "e"])
        self.assertEqual(result.output["counts"]["resolved"], 1)
        self.assertEqual(len(result.output["forecasts"]), 1)
        verify_module_prompt(module, TEXT, packet, outcome=result)
        verify_prediction_scorecard(result, ledger, TEXT, QUERY, prepared_prompt=packet)
        with self.assertRaises(ValueError):
            verify_prediction_scorecard(result, ledger, TEXT, QUERY)
        self.scorer.assert_called_once_with({"base": 0.6, "other": 0.4}, "base")
        self.assertEqual(provider.calls, ["D1", "D2", "D2b", "D5", "D6"])

    def test_unrelated_decisions_cannot_obscure_a_mislinked_selected_evaluation(self):
        for source, key, field, value in (("e", "eval_o", "decision_id", "other"),
                                          ("e", "eval_o", "evaluation_id", "other"),
                                          ("copy", "e", "decision_id", "other")):
            with self.subTest(event=source, field=field), self.assertRaises(ValueError):
                ledger = Ledger(commitment=source == "copy")
                ledger.resolve(commitment=source == "copy")
                event = getattr(ledger, source)
                self.assertEqual(event.record_id, key)
                event.payload[field] = value
                self.audit(ledger)
        self.scorer.assert_not_called()

    def test_invalid_links_unavailable_records_and_nonterminal_outcomes(self):
        for which, key, value in (
            ("h", "hypothesis_id", "h2"), ("h", "status", "draft"), ("h", "created_at", AFTER),
            ("d", "ledger_fingerprint", "changed"), ("d", "as_of", AFTER), ("d", "decision_id", "other"),
            ("o", "outcome_id", "o2"), ("o", "status", "cancelled"), ("o", "status", "unable"),
            ("o", "status", "pending"), ("o", "measured_at", "2025-01-01T00:00:00Z"),
            ("e", "hypothesis_id", "other"), ("e", "realized_scenario", "unknown"),
            ("e", "brier_score", 0.16), ("e", "outcome_id", "other"),
        ):
            with self.subTest(which=which, field=key), self.assertRaises(ValueError):
                ledger = Ledger()
                ledger.resolve()
                getattr(ledger, which).payload[key] = value
                self.audit(ledger)
        self.scorer.assert_not_called()

    def test_premature_or_inconsistent_commitment_is_rejected(self):
        for which, key, value in (
            ("c", "forecast_as_of", END), ("c", "earliest_evaluation_at", AFTER),
            ("c", "commitment_id", "other"), ("c", "scenarios", []),
            ("c", "scenarios", [{"name": "base", "probability": 1}, {"name": "other", "probability": 0}]),
            ("copy", "brier_score", 0.16), ("copy", "commitment_id", "other"),
        ):
            with self.subTest(which=which, key=key), self.assertRaises(ValueError):
                ledger = Ledger(commitment=True)
                ledger.resolve(commitment=True)
                getattr(ledger, which).payload[key] = value
                self.audit(ledger)
        self.scorer.assert_not_called()

    def test_each_decision_has_one_terminal_outcome_and_one_canonical_evaluation(self):
        for kind in ("prediction.evaluated", "outcome.recorded"):
            ledger = Ledger()
            ledger.resolve()
            ledger.add(kind, "other", END, outcome_id="other", decision_id="d", status="cancelled", measured_at=END)
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "Ambiguous"):
                self.audit(ledger)
        self.scorer.assert_not_called()

    def test_bad_queries_and_changed_snapshot_stop_execution(self):
        for ids in (None, "d", [], ["d", "d"], ["d", "missing"], [" d"], [False]):
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                self.audit(Ledger(), dict(QUERY, decision_ids=ids))
        for changed in (dict(events=True), dict(events=1), dict(valid=1), dict(fingerprint="stale")):
            ledger = Ledger()
            ledger.resolve()
            ledger.verify = Mock(return_value=dict(ledger.verify(), **changed))
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, "Ledger"):
                self.audit(ledger)
        self.scorer.assert_not_called()

    def test_selected_records_changed_by_scorer_are_rejected_at_verification(self):
        ledger = Ledger()
        ledger.resolve()
        def change(*args):
            ledger.e.event_hash = fingerprint("new evaluation")
            return 0.32
        self.scorer.side_effect = change
        with self.assertRaisesRegex(ValueError, "changed"):
            self.audit(ledger)
        self.assertEqual(self.receipts[-1]["phase"], "verify")
        self.assertEqual(self.receipts[-1]["status"], "rejected")

    def test_rehashed_output_is_compared_to_original_ledger(self):
        ledger = Ledger()
        ledger.resolve()
        result = self.audit(ledger, enabled=False)
        report = dict(result.output, mean_brier_score=0.16)
        receipt = dict(result.receipt, output_id=fingerprint(report))
        changed = Outcome(receipt, report, fingerprint(receipt))
        with self.assertRaisesRegex(ValueError, "does not match"):
            verify_prediction_scorecard(changed, ledger, TEXT, QUERY, enabled=False)
        self.scorer.assert_called_once()
