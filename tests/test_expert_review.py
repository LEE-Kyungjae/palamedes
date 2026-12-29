"""Portable module review, provider call limits and checkpoint replay."""

import json
import unittest
from copy import deepcopy
from dataclasses import replace
from unittest.mock import patch

from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, verify_planning_generation
from palamedes_sdk.expert_domains import PLANNING, planning_selection
from palamedes_sdk.expert_prompt import Technique, expert_prompt
from palamedes_sdk.expert_review import (
    ReviewBudget, prepare_module_prompt, review_call_budget, run_prompt_review, verify_module_prompt,
)
from palamedes_sdk.modules import Module, Outcome, run_module
from test_expert_prompt import RecordingProvider
from test_planning_evidence import cite, local_observation


class StageProvider:
    def __init__(self, *, repair=False, fail_at=None):
        self.repair, self.fail_at = repair, fail_at
        self.calls = []
        self.inputs = []

    def __call__(self, stage, data):
        self.calls.append(stage)
        self.inputs.append(deepcopy(data))
        if stage == self.fail_at:
            raise RuntimeError("Provider stopped")
        terms = [item["term"] for item in data["guidance"]["techniques"]]
        if stage == "D2":
            return {term: f"Check {term} against the request." for term in terms}
        if stage.startswith("D6"):
            return {"pass": True, "issues": []}
        if self.repair and stage == "D5":
            return {"text": "Missing terms."}
        return {"text": f"{stage} Verify {' and '.join(terms)} before release."}


class PromptReviewTests(unittest.TestCase):
    def setUp(self):
        self.request = "출처 추적을 개선해"
        self.technique = Technique("audit", "Data Provenance", "출처 추적", "Record sources",
                                   "Check original records", "host procedure")
        self.executed, self.checks, self.receipts, self.saved = [], [], [], []

        def execute(inputs, guidance):
            self.executed.append((inputs, guidance))
            return {"result": "ok"}

        self.module = Module("audit", "1", (self.technique,), execute, lambda *_: ("local",),
                             check_input=self.checks.append)
        self.guidance = expert_prompt(self.request, self.module.domain, self.module.techniques)

    def prepare(self, provider, **options):
        return prepare_module_prompt(self.module, self.request, provider, checkpoint=self.saved.append,
                                     **dict({"depth": 4}, **options))

    def test_budget_includes_reserved_calls_and_repairs_are_indivisible(self):
        for depth in (0, 2, 3, 4):
            for selected in (True, False):
                guidance = self.guidance if selected else {}
                floor = 2 + (depth + 2 if depth and selected else 0)
                ceiling = floor + 2 if floor > 2 else floor
                self.assertEqual(review_call_budget(guidance, depth=depth, reserved_calls=2),
                                 ReviewBudget(floor, ceiling))
                for cap in range(floor - 1, ceiling + 1):
                    with self.subTest(depth=depth, selected=selected, cap=cap):
                        provider = StageProvider(repair=True)
                        kwargs = dict(depth=depth, reserved_calls=2, max_calls=cap)
                        if cap < ceiling:
                            with self.assertRaisesRegex(ValueError, "budget"):
                                run_prompt_review(self.request, guidance, provider, **kwargs)
                            self.assertEqual(len(provider.calls), 0 if cap < floor else floor - 2)
                            self.assertNotIn("D7", provider.calls)
                        else:
                            result = run_prompt_review(self.request, guidance, provider, **kwargs)
                            self.assertEqual(len(provider.calls) + 2, ceiling)
                            self.assertEqual(len(result["stages"]), len(provider.calls))
        provider = StageProvider()
        for options in ({"max_calls": True}, {"depth": True}, {"depth": 1}, {"depth": 4.0},
                        {"reserved_calls": -1}, {"reserved_calls": False}):
            with self.assertRaises(ValueError):
                run_prompt_review(self.request, self.guidance, provider, **{"depth": 2, **options})
        self.assertFalse(provider.calls)

    def test_resume_at_every_stage_matches_an_uninterrupted_run(self):
        expected = self.prepare(StageProvider(repair=True))
        stages = list(expected["stages"])
        self.assertEqual(stages, "D1 D2 D3 D4 D5 D6 D7 D6b".split())
        for i, stage in enumerate(stages):
            with self.subTest(stage=stage):
                self.saved.clear()
                before = StageProvider(repair=True, fail_at=stage)
                with self.assertRaises(RuntimeError):
                    self.prepare(before, max_calls=8)
                self.assertEqual(before.calls, stages[:i + 1])
                self.assertEqual(len(self.saved), i)
                state = json.loads(json.dumps(self.saved[-1])) if i else None
                after = StageProvider(repair=True)
                result = self.prepare(after, max_calls=8, resume=state)
                self.assertEqual(result, expected)
                self.assertEqual(after.calls, stages[i:])
                self.assertEqual(len(self.saved), len(stages))
                saved = json.loads(json.dumps(self.saved[-1], sort_keys=True))
                self.assertNotIn(self.request, str(saved))
                completed = StageProvider()
                self.assertEqual(self.prepare(completed, resume=saved), expected)
                self.assertFalse(completed.calls)

    def test_repair_after_a_budget_stop_does_not_repeat_first_review(self):
        provider = StageProvider(repair=True)
        with self.assertRaisesRegex(ValueError, "budget"):
            self.prepare(provider, depth=2, max_calls=5)
        self.assertEqual(provider.calls, ["D1", "D2", "D5", "D6"])
        state = self.saved[-1]
        retry = StageProvider()
        with self.assertRaisesRegex(ValueError, "budget"):
            self.prepare(retry, depth=2, max_calls=5, resume=state)
        self.assertFalse(retry.calls)
        result = self.prepare(retry, depth=2, max_calls=6, resume=state)
        self.assertEqual(retry.calls, ["D7", "D6b"])
        self.assertEqual(result["review"]["selected"], "D7")
        self.assertEqual(len(state["steps"]), 4)

    def test_invalid_checkpoints_cannot_trigger_or_skip_calls(self):
        self.prepare(StageProvider())
        state = self.saved[2]
        for key, value in (("stage", "D4"), ("inputs_id", "wrong"), ("output", {"text": "changed"})):
            bad = deepcopy(state)
            bad["steps"][0][key] = value
            provider = StageProvider()
            with self.assertRaisesRegex(ValueError, "checkpoint"):
                self.prepare(provider, resume=bad)
            bad.pop("checkpoint_id")
            bad["checkpoint_id"] = fingerprint(bad)
            with self.assertRaisesRegex(ValueError, "checkpoint"):
                self.prepare(provider, resume=bad)
            self.assertFalse(provider.calls)
        modified = replace(self.technique, check="another check")
        for module, request, depth in ((replace(self.module, version="2"), self.request, 4),
                                       (replace(self.module, techniques=(modified,)), self.request, 4),
                                       (self.module, self.request + "!", 4), (self.module, self.request, 3)):
            provider = StageProvider()
            with self.assertRaisesRegex(ValueError, "checkpoint"):
                prepare_module_prompt(module, request, provider, depth=depth, resume=state)
            self.assertFalse(provider.calls)

    def test_only_validated_stages_are_saved_and_a_final_negative_verdict_is_terminal(self):
        for stage in ("D1", "D2", "D3", "D4", "D5", "D6", "D7", "D6b"):
            self.saved.clear()
            provider = StageProvider(repair=True)

            def malformed(current, inputs):
                return {} if current == stage else provider(current, inputs)

            with self.subTest(stage=stage), self.assertRaisesRegex(ValueError, "Invalid " + stage):
                self.prepare(malformed)
            resume = self.saved[-1] if self.saved else None
            self.assertEqual(len(self.saved), len(provider.calls))
            retry = StageProvider(repair=True)
            self.prepare(retry, resume=resume)
            self.assertEqual(retry.calls[0], stage)

        provider = StageProvider(repair=True)

        def rejected(stage, inputs):
            if stage == "D6b":
                return {"pass": False, "issues": ["Out of scope"]}
            return provider(stage, inputs)

        with self.assertRaisesRegex(ValueError, "failed review"):
            self.prepare(rejected)
        self.assertEqual(self.saved[-1]["steps"][-1]["stage"], "D6b")
        retry = StageProvider()
        with self.assertRaisesRegex(ValueError, "failed review"):
            self.prepare(retry, resume=self.saved[-1])
        self.assertFalse(retry.calls)

    def test_private_checkpoint_errors_stop_before_the_next_call(self):
        provider = StageProvider()

        def refuse(state):
            state.clear()
            raise OSError("host storage unavailable")

        with self.assertRaises(OSError):
            prepare_module_prompt(self.module, self.request, provider, depth=2, checkpoint=refuse)
        self.assertEqual(provider.calls, ["D1"])
        for response in ({"text": float("nan")}, {"text": "ok", 1: "bad"}, {"text": ("tuple",)}):
            with self.assertRaises(ValueError):
                self.prepare(lambda *_: response)
        self.assertFalse(self.saved)

    def test_verified_advice_is_delivered_without_sending_data_or_publishing_the_stages(self):
        provider = StageProvider(repair=True)
        packet = self.prepare(provider)
        self.assertFalse(self.executed or self.checks)
        data = {"private": "host-only"}
        outcome = run_module(self.module, self.request, data, record=self.receipts.append, prepared_prompt=packet)
        advice = verify_module_prompt(self.module, self.request, json.loads(json.dumps(packet)), outcome=outcome)
        self.assertEqual(self.executed, [(data, advice)])
        self.assertEqual(advice["reviewed_prompt"], packet["prompt"])
        self.assertEqual(outcome.receipt["module_prompt_id"], fingerprint(packet))
        self.assertNotIn("stages", advice)
        self.assertNotIn("host-only", str([packet, self.saved, provider.inputs, outcome.receipt]))
        self.assertNotIn(packet["prompt"], str(outcome.receipt))
        self.assertEqual(len(provider.calls), 8)
        bare = run_module(self.module, self.request, data, record=self.receipts.append)
        self.assertNotIn("module_prompt_id", bare.receipt)
        self.assertNotIn("reviewed_prompt", self.executed[-1][1])
        with self.assertRaisesRegex(ValueError, "receipt"):
            verify_module_prompt(self.module, self.request, packet, outcome=bare)

    def test_forged_prompts_are_rejected_before_input_checks_or_execution(self):
        packet = self.prepare(StageProvider())
        modified = deepcopy(packet)
        modified["stages"]["D1"]["text"] = "new criterion"
        for changes in ({"version": "2"}, {"domain": "other"}, {"contract": "wrong"},
                        {"prompt": "Different"}, {"stages": modified["stages"]},
                        {"review": {}}, {"guidance": {}}, {"execution_authority_issued": True}):
            with self.subTest(fields=changes.keys()), self.assertRaises(ValueError):
                run_module(self.module, self.request, {}, record=self.receipts.append,
                           prepared_prompt={**packet, **changes})
            self.assertEqual(self.receipts[-1]["phase"], "input")
        for request, enabled in ((self.request + "!", True), (self.request, False)):
            with self.assertRaises(ValueError):
                run_module(self.module, request, {}, enabled=enabled,
                           record=self.receipts.append, prepared_prompt=packet)
        self.assertFalse(self.checks or self.executed)
        self.assertNotIn(packet["prompt"], str(self.receipts))
        outcome = run_module(self.module, self.request, {}, record=self.receipts.append, prepared_prompt=packet)
        bad = dict(outcome.receipt, module_prompt_id="wrong")
        with self.assertRaisesRegex(ValueError, "receipt"):
            verify_module_prompt(self.module, self.request, packet,
                                 outcome=Outcome(bad, outcome.output, fingerprint(bad)))

    def test_field_selection_non_goals_and_explicit_bypass(self):
        module = replace(self.module, domain="planning", techniques=PLANNING)
        mission = {"mission": "Plan a trial.", "consequential_choice": "One team first",
                   "success_signal": "Repeat use."}
        provider = StageProvider()
        self.assertIsNone(self.prepare(provider, depth=0, max_calls=0))
        self.assertIsNone(prepare_module_prompt(module, "중지해줘", provider, depth=4, max_calls=0))
        self.assertIsNone(prepare_module_prompt(module, mission["mission"], provider, depth=4))
        excluded = planning_selection(dict(mission, non_goals=["승인 조건"]))
        self.assertIsNone(prepare_module_prompt(module, mission["mission"], provider, depth=4, selection=excluded))
        self.assertFalse(provider.calls)
        context = planning_selection(mission)
        packet = prepare_module_prompt(module, mission["mission"], provider, depth=2, selection=context)
        self.assertEqual(len(provider.calls), 4)
        self.assertNotIn("Repeat use.", str(provider.inputs))
        with self.assertRaises(ValueError):
            verify_module_prompt(module, mission["mission"], packet, selection=excluded)
        verify_module_prompt(module, mission["mission"], packet, selection=context)


class PlanningReviewTests(unittest.TestCase):
    def setUp(self):
        self.mission = {"mission": "승인 조건"}
        self.source = local_observation()
        self.records, self.checkpoints = [], []
        self.settings = dict(planning_stage="direction", expert_depth=2, context="private context",
                             record=self.records.append, evidence=self.source)
        provider = RecordingProvider([{"text": "criteria"}, {"Decision Gate": "stop before delivery"},
                                      {"text": "Apply the Decision Gate."}, {"pass": True, "issues": []}])
        cite(provider.payloads[-1], self.source.checked_observation())
        self.original = generate_planning_brief(self.mission, provider, **self.settings,
                                                review_checkpoint=self.checkpoints.append)
        self.saved = json.loads(json.dumps(self.checkpoints[-1], sort_keys=True))

    def test_completed_review_reuses_usage_and_repeats_only_the_planning_calls(self):
        self.assertEqual(len(self.checkpoints), 4)
        for private in ("private context", self.source.output["note"], "private-path"):
            self.assertNotIn(private, str(self.checkpoints))
        provider = RecordingProvider([])
        cite(provider.payloads[-1], self.source.checked_observation())
        result = generate_planning_brief(self.mission, provider, **self.settings, resume_review=self.saved)
        self.assertEqual(provider.calls, 2)
        self.assertEqual(result["call_count"], 6)
        self.assertEqual(result["review_resume"]["new_calls"], 2)
        for key in ("expert_review", "expert_stages", "provider_usage", "planning_brief"):
            self.assertEqual(result[key], self.original[key])
        for changes in ({"new_calls": 0}, {"reused_calls": 3}, {"reused_calls": True}, {"prefix_id": "bad"}):
            altered = dict(result, review_resume=dict(result["review_resume"], **changes))
            receipt = dict(self.records[-1], output_id=fingerprint(altered))
            with self.assertRaises(ValueError):
                verify_planning_generation(altered, receipt, fingerprint(receipt),
                                           parents=[self.source.receipt], mission_record=self.mission)

    def test_changed_inputs_or_usage_are_rejected_before_invocation(self):
        bad = deepcopy(self.saved)
        bad["usage"][0]["input_tokens"] += 1
        provider = RecordingProvider([])
        for changes in ({"context": "changed"}, {"evidence": local_observation("Changed source.")},
                        {"planning_stage": "approval"}, {"resume_review": bad}, {"resume_review": {}},
                        {"expert_depth": 0}, {"expert_depth": 3}, {"mission_record": dict(self.mission, alt=True)}):
            kwargs = dict(self.settings, mission_record=self.mission, resume_review=self.saved)
            with self.subTest(fields=changes.keys()), self.assertRaises(ValueError):
                generate_planning_brief(provider=provider, **{**kwargs, **changes})
        with patch("palamedes_planning_brief._REVIEW_SYSTEM", "different"):
            with self.assertRaises(ValueError):
                generate_planning_brief(self.mission, provider, **self.settings, resume_review=self.saved)
        self.assertEqual(provider.calls, 0)
