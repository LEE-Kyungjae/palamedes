"""Run with the investment host on PYTHONPATH. Only the temporary ledger is used."""

import tempfile
import unittest
from unittest.mock import Mock, patch

from investment_intelligence.domain import (
    DecisionContract, Evidence, EvidenceQuality, InvestmentHypothesis, InvalidationCondition, Outcome, Scenario,
    ThesisDirection,
)
from investment_intelligence.evaluation import score_scenarios
from investment_intelligence.ledger import InvestmentLedger, LedgerIntegrityError
from investment_intelligence.service import InvestmentService

from palamedes_sdk.modules import run_module
from palamedes_sdk.quant_scorecard import prediction_scorecard_module, verify_prediction_scorecard


START = "2026-01-01T00:00:00Z"
MEASURED = "2026-01-02T00:00:00Z"
LATE = "2026-01-02T00:00:00.000000001Z"
REQUEST = "Verify scenario probabilities at the decision cutoff."


class PredictionServiceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.ledger = InvestmentLedger(folder.name)
        self.host = InvestmentService(self.ledger)
        self.scorer = Mock(wraps=score_scenarios)
        self.module = prediction_scorecard_module(self.ledger, self.scorer)
        self.receipts = []
        with patch("investment_intelligence.ledger.utc_now", return_value=START):
            evidence = [self.host.register_evidence(
                Evidence("fixture", "inventory", claim, START, START, START, EvidenceQuality.CURATED, claim)
            ) for claim in ("support", "counter")]
            hypothesis = InvestmentHypothesis(
                asset="fixture", claim="Synthetic forecast", direction=ThesisDirection.NEUTRAL, horizon="1d",
                supporting_evidence=(evidence[0],), contradicting_evidence=(evidence[1],),
                assumptions=(), unknowns=(), confidence=0.5, confidence_method="fixture",
                invalidation_conditions=(InvalidationCondition("stock", "<", 0, "1d", "fixture"),),
                scenarios=(Scenario("up", 0.8, "increase"), Scenario("other", 0.2, "other outcome")),
                causal_chain=("arrival", "change"), created_at=START,
            )
            key = self.host.register_hypothesis(hypothesis)
            self.ids = [self.host.create_decision(
                DecisionContract(key, "observe", f"case {i}", START, self.ledger.fingerprint, 0)
            ) for i in range(5)]

    def audit(self, inputs):
        return run_module(self.module, REQUEST, inputs, record=self.receipts.append)

    def test_pending_terminal_states_and_late_evaluation_replay(self):
        early = dict(decision_ids=self.ids, cutoff=MEASURED)
        later = dict(early, cutoff=LATE)
        with patch("investment_intelligence.ledger.utc_now", return_value=MEASURED):
            a, b = [self.host.record_outcome(Outcome(key, MEASURED, "evaluated", 1, 0)) for key in self.ids[:2]]
            self.host.record_outcome(Outcome(self.ids[2], MEASURED, "cancelled"))
            self.host.record_outcome(Outcome(self.ids[3], MEASURED, "unable"))
            self.host.evaluate_outcome(a, realized_scenario="up")
        first = self.audit(early)
        self.assertAlmostEqual(first.output["mean_brier_score"], 0.08)
        self.assertEqual(first.output["counts"], {"resolved": 1, "pending": 2, "unable": 1, "cancelled": 1})
        with patch("investment_intelligence.ledger.utc_now", return_value=LATE):
            self.host.evaluate_outcome(b, realized_scenario="other")
        original = self.ledger.events_path.read_bytes()
        self.assertEqual(self.audit(early), first)
        second = self.audit(later)
        report = self.host.prediction_report()
        self.assertEqual(second.output["counts"]["resolved"], report["sample_size"])
        self.assertAlmostEqual(second.output["mean_brier_score"], report["overall"]["mean_brier_score"])
        self.assertEqual(self.scorer.call_count, 4)
        verify_prediction_scorecard(first, self.ledger, REQUEST, early)
        verify_prediction_scorecard(second, self.ledger, REQUEST, later)
        self.assertEqual(self.scorer.call_count, 4)
        self.assertEqual(self.ledger.events_path.read_bytes(), original)
        self.assertNotIn("Synthetic forecast", str(self.receipts))

    def test_damaged_ledger_stops_before_scoring(self):
        path = self.ledger.events_path
        original = path.read_bytes()
        self.assertIn(b"Synthetic forecast", original)
        path.write_bytes(original.replace(b"Synthetic forecast", b"Changed forecast"))
        with self.assertRaises(LedgerIntegrityError):
            self.audit(dict(decision_ids=self.ids, cutoff=LATE))
        self.scorer.assert_not_called()
        self.assertEqual(self.receipts[-1]["status"], "rejected")


if __name__ == "__main__":
    unittest.main()
