"""Run with the investment package installed or ../laplaces-demon/src on PYTHONPATH."""

import unittest

from investment_intelligence.evaluation import evaluate_prediction, prediction_ledger_report, score_scenarios

from palamedes_sdk.modules import run_module
from palamedes_sdk.quant_predictions import scenario_score_module


class ScenarioHostTests(unittest.TestCase):
    def test_frozen_predictions_use_all_categories_including_two_way_forecasts(self):
        module = scenario_score_module(score_scenarios)
        hypotheses, evaluations, scores = [], [], []
        for index, (weights, actual, expected) in enumerate((
            ((0.8, 0.2), 0, 0.08),
            ((0.55, 0.25, 0.20), 1, 0.905),
            ((0.2, 0.6, 0.2), 1, 0.24),
            ((0, 1), 1, 0.0),
            ((0, 1), 0, 2.0),
        )):
            hypothesis = {"hypothesis_id": f"h{index}", "scenarios": [
                {"name": str(label), "probability": p} for label, p in enumerate(weights)
            ]}
            decision = {"hypothesis_id": f"h{index}", "decision_id": f"d{index}"}
            outcome = {"decision_id": f"d{index}", "realized_return_pct": 0, "benchmark_return_pct": 0}
            evaluation = evaluate_prediction(hypothesis=hypothesis, decision=decision, outcome=outcome,
                                             realized_scenario=str(actual)).to_dict()
            records = []
            inputs = dict(hypothesis=hypothesis, decision=decision, evaluation=evaluation)
            result = run_module(module, "Check scenario probabilities.", inputs, record=records.append)
            report = result.checked_output("quant")
            self.assertAlmostEqual(report["brier_score"], expected)
            self.assertEqual(report["scenario_count"], len(weights))
            self.assertEqual(records, [result.receipt])
            scores.append(report["brier_score"])
            hypotheses.append(hypothesis)
            evaluations.append(evaluation)
        ledger = prediction_ledger_report(hypotheses, evaluations)
        self.assertEqual(ledger["reliability"], "insufficient")
        self.assertAlmostEqual(ledger["overall"]["mean_brier_score"], sum(scores) / len(scores))

        altered = dict(evaluations[0], brier_score=0.04)
        with self.assertRaisesRegex(ValueError, "recorded"):
            run_module(module, "Check scenario probabilities.",
                       dict(hypothesis=hypotheses[0], decision={"hypothesis_id": "h0", "decision_id": "d0"},
                            evaluation=altered), record=records.append)
        self.assertEqual(records[-1]["status"], "rejected")


if __name__ == "__main__":
    unittest.main()
