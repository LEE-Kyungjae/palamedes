"""Quant must preserve the host's score scale even with reviewed prompt guidance."""

import unittest
from copy import deepcopy
from dataclasses import replace
from unittest.mock import Mock

from palamedes_planning_brief import preview_planning_prompt
from palamedes_sdk.expert_review import prepare_module_prompt, preview_module_prompt, verify_module_prompt
from palamedes_sdk.modules import run_module
from palamedes_sdk.quant_predictions import scenario_score_module
from test_review_term_limit import NarrowingProvider


REQUEST = "시나리오별 확률을 검증해"


def forecast():
    return {
        "hypothesis": {"hypothesis_id": "h1", "private": "never copy",
                       "scenarios": [{"name": "up", "probability": 0.8}, {"name": "down", "probability": 0.2}]},
        "decision": {"hypothesis_id": "h1", "decision_id": "d1"},
        "evaluation": {"hypothesis_id": "h1", "decision_id": "d1", "realized_scenario": "up",
                       "brier_score": 0.08},
    }


class ScenarioScoreTests(unittest.TestCase):
    def setUp(self):
        self.scorer = Mock(return_value=0.08)
        self.module = scenario_score_module(self.scorer)
        self.receipts = []

    def audit(self, inputs, **kwargs):
        return run_module(self.module, REQUEST, inputs, record=self.receipts.append, **kwargs)

    def test_advice_matches_planning_only_when_quant_is_selected(self):
        for text in (REQUEST, "시나리오 확률 검증", "브리어 점수 비교", "Compare scenario probabilities.",
                     "Check the probability forecasts", "Verify Brier loss"):
            with self.subTest(text=text):
                preview = preview_module_prompt(self.module, text, depth=2)
                advice, = preview["guidance"]["techniques"]
                self.assertEqual(advice["term"], "Brier Score")
                self.assertIn("0~1", advice["action"])
                self.assertIn("0~2", advice["action"])
                self.assertIn("미확정", advice["check"])
                self.assertIn("brier_score_loss", advice["source"])
                self.assertEqual(preview["calls"]["minimum"], 4)
                mission = {"mission": text}
                self.assertFalse(preview_planning_prompt(mission)["guidance"])
                joined = preview_planning_prompt(mission, supporting_domains=("quant",))
                self.assertEqual(joined["guidance"]["techniques"], [advice])
        for text in ("시나리오 확률은 제외", "브라이어 점수 그대로 보여줘", "Skip scenario probabilities",
                     "예측 확률 비교, 용어 보강 끄기", "영화 시나리오 작성"):
            with self.subTest(text=text):
                self.assertFalse(preview_module_prompt(self.module, text, depth=2)["guidance"])
        self.scorer.assert_not_called()

    def test_full_score_survives_review_shortlist_and_replay(self):
        text = REQUEST + ". 워크포워드 검증도 해줘"
        provider = NarrowingProvider(choice={"terms": ["Brier Score"]})
        packet = prepare_module_prompt(self.module, text, provider, depth=2, term_limit=1, max_calls=5)
        self.scorer.assert_not_called()
        self.assertEqual(provider.calls, ["D1", "D2", "D2b", "D5", "D6"])
        inputs = forecast()
        saved = deepcopy(inputs)
        result = run_module(self.module, text, inputs, record=self.receipts.append, prepared_prompt=packet)
        self.assertEqual(inputs, saved)
        advice = verify_module_prompt(self.module, text, packet, outcome=result)
        self.assertEqual([row["term"] for row in advice["techniques"]], ["Brier Score"])
        self.scorer.assert_called_once_with({"up": 0.8, "down": 0.2}, "up")
        data = result.checked_output("quant")
        self.assertEqual(data["status"], "resolved")
        self.assertAlmostEqual(data["brier_score"], 0.08)
        self.assertEqual(data["scale"], "sum_of_squared_errors_0_to_2")
        self.assertEqual(result.receipt["evidence_ids"], ["h1", "d1"])
        self.assertFalse(result.receipt["execution_authority_issued"])
        self.assertNotIn("never copy", str(result))
        with self.assertRaises(ValueError):
            result.export_observation()

    def test_pending_is_explicit_and_does_not_invoke_host(self):
        inputs = forecast()
        del inputs["evaluation"]
        with self.assertRaises(ValueError):
            self.audit(inputs)
        outcome = self.audit(dict(inputs, evaluation=None), enabled=False)
        self.assertFalse(outcome.receipt["terms"])
        report = outcome.checked_output()
        self.assertEqual(report["status"], "pending")
        self.assertIsNone(report["brier_score"])
        self.assertIsNone(report["realized_scenario"])
        self.scorer.assert_not_called()

    def test_reject_invalid_or_unlinked_inputs_before_scoring(self):
        for key, changes in (
            ("hypothesis", {"hypothesis_id": " h1"}),
            ("decision", {"decision_id": False}), ("decision", {"hypothesis_id": "other"}),
            ("evaluation", {"decision_id": "d2"}), ("evaluation", {"hypothesis_id": "h2"}),
            ("evaluation", {"realized_scenario": "later"}), ("evaluation", {"brier_score": 0.04}),
            ("evaluation", {"brier_score": "0.08"}), ("evaluation", {"brier_score": False}),
        ):
            with self.subTest(key=key, changes=changes), self.assertRaises(ValueError):
                inputs = forecast()
                inputs[key].update(changes)
                self.audit(inputs)
        for scenarios in (None, "later", [], [{"name": "only", "probability": 1}],
                          [{"name": "up", "probability": 0.8}, {"name": "up", "probability": 0.2}],
                          [None, {}], [{"name": " x", "probability": 1}, {"name": "y", "probability": 0}]):
            with self.subTest(scenarios=scenarios), self.assertRaises(ValueError):
                inputs = forecast()
                inputs["hypothesis"]["scenarios"] = scenarios
                self.audit(inputs)
        for value in (True, False, "0.8", -0.1, 0.7, 1.1, float("nan"), None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                inputs = forecast()
                inputs["hypothesis"]["scenarios"][0]["probability"] = value
                self.audit(dict(inputs, evaluation=None))
        self.scorer.assert_not_called()
        self.assertTrue(all(row["status"] == "rejected" for row in self.receipts))
        self.assertNotIn("never copy", str(self.receipts))

    def test_half_scores_and_failed_host_checks_never_appear_as_verified(self):
        for score in (0.04, 0.0801, False, None, 3, float("inf"), "0.08"):
            with self.subTest(score=score), self.assertRaisesRegex(ValueError, "host"):
                self.scorer.return_value = score
                self.audit(forecast())
        inputs = forecast()
        for row, value in zip(inputs["hypothesis"]["scenarios"], (1 - 1e-9, 1e-9)):
            row["probability"] = value
        score = (1 - (1 - 1e-9)) ** 2 + 1e-18
        self.scorer.return_value = score
        inputs["evaluation"]["brier_score"] = score / 2
        with self.assertRaisesRegex(ValueError, "recorded"):
            self.audit(inputs)
        inputs["evaluation"]["brier_score"] = score
        self.scorer.return_value = score / 2
        with self.assertRaisesRegex(ValueError, "host"):
            self.audit(inputs)
        self.assertTrue(all(row["status"] == "rejected" for row in self.receipts))

    def test_output_cannot_change_between_score_and_verification(self):
        execute = self.module.execute
        self.module = replace(self.module, execute=lambda *args: dict(execute(*args), scale="binary"))
        with self.assertRaisesRegex(ValueError, "Changed"):
            self.audit(forecast())
        self.assertEqual(self.receipts[-1]["phase"], "verify")
