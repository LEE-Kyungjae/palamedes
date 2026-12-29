"""A diagnostic review changes the checks, retaining the bounded stage protocol."""

from copy import deepcopy
import unittest

from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, preview_planning_prompt, verify_planning_generation
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.expert_review import (
    prepare_module_prompt, preview_module_prompt, review_call_budget, verify_module_prompt,
)
from palamedes_sdk.modules import run_module
from test_review_term_limit import DOMAINS, REQUEST, TIME, NarrowingProvider, module


class DiagnosticReviewTests(unittest.TestCase):
    def test_repair_and_shortlist_keep_the_selected_meaning_and_original_request(self):
        host = module()
        provider = NarrowingProvider(repair=True)
        options = dict(depth=4, diagnostic=True, term_limit=1)
        preview = preview_module_prompt(host, REQUEST, **options)
        ordinary = preview_module_prompt(host, REQUEST, depth=4, term_limit=1)
        self.assertEqual(preview, dict(ordinary, diagnostic=True))
        packet = prepare_module_prompt(host, REQUEST, provider, max_calls=9, **options)
        self.assertEqual(provider.calls, preview["review_stages"] + preview["repair_stages"])
        inputs = dict(zip(provider.calls, provider.inputs))
        for stage, phrase in (
            ("D1", "competing hypotheses"), ("D2", "experiment"), ("D2b", "competing causes"),
            ("D3", "evidence sources"), ("D4", "permissions"), ("D5", "disprove"),
            ("D6", "falsification"), ("D7", "recovery"), ("D6b", "regression"),
        ):
            self.assertIn(phrase, inputs[stage]["instruction"])
            self.assertEqual(inputs[stage]["original"], REQUEST)
        self.assertEqual(inputs["D6"]["instruction"], inputs["D6b"]["instruction"])
        for stage in ("D3", "D4", "D5", "D6", "D7", "D6b"):
            self.assertEqual(inputs[stage]["meanings"], {TIME: packet["stages"]["D2"][TIME]})
        self.assertEqual(packet["review"]["selected"], "D7")
        self.assertIs(packet["review"]["diagnostic"], True)
        outcome = run_module(host, REQUEST, {}, prepared_prompt=packet, record=lambda _: None)
        checked = verify_module_prompt(host, REQUEST, packet, outcome=outcome)
        self.assertEqual(outcome.output["applied"], checked)
        self.assertFalse(outcome.receipt["execution_authority_issued"])

    def test_checkpoints_cannot_cross_modes_even_when_provider_replies_match(self):
        for diagnostic in (False, True):
            for host, text in ((quant_module(self.fail), "백테스트 시점 편향 원인 분석"),
                               (collection_module(self.fail), "중복 수집 원인 분석")):
                settings = dict(depth=3, diagnostic=diagnostic)
                states = []
                packet = prepare_module_prompt(host, text, NarrowingProvider(), checkpoint=states.append, **settings)
                for saved in states:
                    with self.assertRaisesRegex(ValueError, "checkpoint"):
                        prepare_module_prompt(host, text, self.fail, depth=3, diagnostic=not diagnostic, resume=saved)
                replayed = prepare_module_prompt(host, text, self.fail, resume=states[-1], **settings)
                self.assertEqual(packet, replayed)
                if diagnostic:
                    del packet["review"]["diagnostic"]
                    packet["review"]["version"] = "expert-review/1"
                else:
                    packet["review"].update(diagnostic=True, version="expert-review/3")
                with self.assertRaisesRegex(ValueError, "review record"):
                    verify_module_prompt(host, text, packet)

    def test_diagnostic_mode_is_explicit_and_obeys_exclusions_and_the_repair_limit(self):
        host = collection_module(self.fail)
        for depth, diagnostic in ((0, True), (4, "false"), (2, 1), (4, None)):
            with self.assertRaises(ValueError):
                review_call_budget({}, depth=depth, diagnostic=diagnostic)
            with self.assertRaises(ValueError):
                prepare_module_prompt(host, "중복 수집", self.fail, depth=depth, diagnostic=diagnostic)
        self.assertIsNone(prepare_module_prompt(host, "중복 수집은 제외", self.fail,
                                               depth=4, diagnostic=True, max_calls=0))
        provider = NarrowingProvider(repair=True)
        with self.assertRaisesRegex(ValueError, "repair"):
            prepare_module_prompt(host, "중복 수집", provider, depth=2, diagnostic=True, max_calls=5)
        self.assertEqual(provider.calls, ["D1", "D2", "D5", "D6"])


class DiagnosticPlanningTests(unittest.TestCase):
    def test_planning_inputs_and_review_must_agree_even_after_recomputing_ids(self):
        mission = {"mission": REQUEST}
        settings = dict(expert_depth=3, expert_diagnostic=True, supporting_domains=DOMAINS,
                        expert_term_limit=1, max_calls=8)
        preview = preview_planning_prompt(mission, **settings)
        self.assertTrue(preview["diagnostic"])
        records, states = [], []
        result = generate_planning_brief(mission, NarrowingProvider(), planning_stage="direction",
                                         record=records.append, review_checkpoint=states.append, **settings)
        self.assertEqual(result["call_count"], preview["calls"]["minimum"])
        self.assertEqual(result["planning_inputs"]["contract"], "palamedes-planning-inputs/3")
        self.assertEqual(result["expert_review"]["version"], "expert-review/3")

        def verify(value):
            receipt = dict(records[0], output_id=fingerprint(value))
            return verify_planning_generation(value, receipt, fingerprint(receipt), mission_record=mission)

        self.assertTrue(verify(result)["diagnostic_reviewed"])
        for part, key in (("expert_review", "diagnostic"), ("planning_inputs", "expert_diagnostic")):
            for flag in (False, 1, None):
                changed = deepcopy(result)
                changed[part][key] = flag
                with self.assertRaises(ValueError):
                    verify(changed)
        with self.assertRaisesRegex(ValueError, "Missing planning inputs"):
            verify({k: v for k, v in result.items() if k != "planning_inputs"})
        retry = NarrowingProvider()
        with self.assertRaisesRegex(ValueError, "checkpoint"):
            generate_planning_brief(mission, retry, resume_review=states[0], planning_stage="direction",
                                    **dict(settings, expert_diagnostic=False))
        self.assertEqual((retry.calls, retry.plans), ([], []))

    def test_excluded_guidance_does_not_claim_a_diagnostic_review(self):
        mission = {"mission": "승인 조건과 가설은 그대로"}
        provider = NarrowingProvider()
        records = []
        result = generate_planning_brief(mission, provider, expert_depth=4, expert_diagnostic=True,
                                         record=records.append, planning_stage="direction", max_calls=2)
        report = verify_planning_generation(result, records[0], fingerprint(records[0]), mission_record=mission)
        self.assertTrue(report["inputs_checked"])
        self.assertNotIn("diagnostic_reviewed", report)
        self.assertEqual((provider.calls, len(provider.plans)), ([], 2))
