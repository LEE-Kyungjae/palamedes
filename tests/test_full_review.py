"""The second review can improve a passing candidate or preserve it as a fallback."""

from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from palamedes import build_parser, default_plan
from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, preview_planning_prompt, verify_planning_generation
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.expert_review import prepare_module_prompt, preview_module_prompt, verify_module_prompt
from palamedes_sdk.local_files import write_new_json
from palamedes_sdk.modules import run_module
from palamedes_sdk.review_summary import summarize_module_prompt
from test_quant_handoff import cli
from test_review_term_limit import DOMAINS, REQUEST, NarrowingProvider, module


class TwoCandidates(NarrowingProvider):
    def __init__(self, *rejected, **options):
        self.rejected = rejected
        super().__init__(**options)

    def __call__(self, stage, data):
        response = super().__call__(stage, data)
        if stage not in self.rejected:
            return response
        if stage in ("D5", "D7"):
            return {"text": "Missing all technical terms."}
        return {"pass": False, "issues": ["private-token"]}


class FullReviewTests(unittest.TestCase):
    def test_only_a_passing_candidate_can_reach_the_module(self):
        host = module()
        for first in (None, "D5", "D6"):
            for second in (None, "D7", "D6b"):
                with self.subTest(first=first, second=second):
                    provider = TwoCandidates(first, second)
                    if first and second:
                        with self.assertRaisesRegex(ValueError, "failed review") as failed:
                            prepare_module_prompt(host, REQUEST, provider, depth=2, full=True)
                        self.assertNotIn("private-token", str(failed.exception))
                        continue
                    packet = prepare_module_prompt(host, REQUEST, provider, depth=2, full=True)
                    chosen = "D5" if second else "D7"
                    self.assertEqual(packet["prompt"], packet["stages"][chosen]["text"])
                    self.assertEqual(provider.calls, ["D1", "D2", "D5", "D6", "D7", "D6b"])
                    result = run_module(host, REQUEST, {}, prepared_prompt=packet, record=lambda _: None)
                    self.assertEqual(result.output["applied"]["reviewed_prompt"], packet["prompt"])
                    summary = summarize_module_prompt(host, REQUEST, packet, outcome=result)
                    self.assertEqual(summary["selected_stage"], chosen)
                    self.assertTrue(summary["full"] and summary["outcome_checked"])
                    self.assertNotIn("private-token", json.dumps([summary, result.output, result.receipt]))

    def test_first_candidate_requires_a_completed_second_verdict_for_fallback(self):
        host = module()
        def malformed(stage, data):
            return {"pass": False, "issues": []} if stage == "D6b" else provider(stage, data)
        provider = TwoCandidates()
        with self.assertRaisesRegex(ValueError, "Invalid D6b"):
            prepare_module_prompt(host, REQUEST, malformed, depth=2, full=True)
        states = []
        with self.assertRaises(RuntimeError):
            prepare_module_prompt(host, REQUEST, TwoCandidates(fail_at="D6b"), depth=2, full=True,
                                  checkpoint=states.append)
        retry = TwoCandidates("D6b")
        packet = prepare_module_prompt(host, REQUEST, retry, depth=2, full=True, resume=states[-1])
        self.assertEqual(retry.calls, ["D6b"])
        self.assertEqual(packet["review"]["selected"], "D5")
        for patch_record in ({"full": False}, {"version": "expert-review/1"}, {"selected": "D7"}):
            altered = deepcopy(packet)
            altered["review"].update(patch_record)
            with self.assertRaises(ValueError):
                verify_module_prompt(host, REQUEST, altered)

    def test_each_host_binds_full_review_to_the_checkpoint_and_total_budget(self):
        for host, text in ((quant_module(self.fail), "백테스트 시점 편향을 검토해"),
                           (collection_module(self.fail), "중복 수집을 검토해")):
            for depth in (2, 3, 4):
                settings = dict(full=True, depth=depth, diagnostic=True)
                count = depth + 4
                preview = preview_module_prompt(host, text, max_calls=count - 1, **settings)
                self.assertFalse(preview["calls"]["can_start"])
                self.assertEqual(preview["repair_stages"], [])
                self.assertEqual(preview["calls"]["minimum"], count)
                with self.assertRaisesRegex(ValueError, "budget"):
                    prepare_module_prompt(host, text, self.fail, max_calls=count - 1, **settings)
                states = []
                packet = prepare_module_prompt(host, text, TwoCandidates(), checkpoint=states.append,
                                               max_calls=count, **settings)
                self.assertEqual(len(states), count)
                for i, state in enumerate(states, 1):
                    with self.assertRaisesRegex(ValueError, "checkpoint"):
                        prepare_module_prompt(host, text, self.fail, resume=state, **dict(settings, full=False))
                    report = preview_module_prompt(host, text, max_calls=count, resume=state, **settings)
                    resume = report["review_resume"]
                    self.assertEqual(resume["pending_stages"], preview["review_stages"][i:])
                    self.assertEqual(resume["optional_stages"], [])
                    self.assertEqual(resume["minimum_new_calls"], count - i)
                    self.assertEqual(resume["maximum_new_calls"], count - i)
                    self.assertIsNone(report["calls"]["can_cover_repair"])
                    retry = TwoCandidates()
                    restored = prepare_module_prompt(host, text, retry, resume=state, **settings)
                    self.assertEqual(retry.calls, resume["pending_stages"])
                    self.assertEqual(packet, restored)

    def test_full_requires_explicit_depth_and_never_bypasses_exclusions(self):
        for depth, flag in ((0, True), (None, True), (2, None), (2, 1), (3, "yes")):
            with self.assertRaises(ValueError):
                preview_module_prompt(module(), REQUEST, depth=depth, full=flag)
            with self.assertRaises(ValueError):
                prepare_module_prompt(module(), REQUEST, self.fail, depth=depth, full=flag)
        no_terms = {"goal": "승인 조건은 그대로"}
        options = dict(planning_stage="direction", max_calls=2, expert_full=True, expert_depth=3)
        plan = preview_planning_prompt(no_terms, **options)
        self.assertEqual((plan["review_stages"], plan["calls"]["minimum"]), ([], 2))
        provider, receipts = TwoCandidates(), []
        result = generate_planning_brief(no_terms, provider, record=receipts.append, **options)
        self.assertEqual(provider.calls, [])
        report = verify_planning_generation(result, receipts[0], fingerprint(receipts[0]), mission_record=no_terms)
        self.assertNotIn("full_reviewed", report)


class FullPlanningTests(unittest.TestCase):
    def test_shortlist_and_diagnostic_review_use_the_same_meanings_on_both_passes(self):
        mission = {"goal": REQUEST}
        settings = dict(expert_depth=4, expert_term_limit=1, expert_full=True, expert_diagnostic=True,
                        supporting_domains=DOMAINS, planning_stage="direction", max_calls=11)
        provider, receipts, states = TwoCandidates("D6b"), [], []
        preview = preview_planning_prompt(mission, **settings)
        self.assertEqual(preview["calls"]["minimum"], 11)
        result = generate_planning_brief(mission, provider, record=receipts.append,
                                         review_checkpoint=states.append, **settings)
        self.assertEqual(len(states), 9)
        self.assertEqual(provider.calls, preview["review_stages"])
        inputs = dict(zip(provider.calls, provider.inputs))
        self.assertEqual(inputs["D6"]["instruction"], inputs["D6b"]["instruction"])
        self.assertEqual(inputs["D7"]["meanings"], inputs["D6b"]["meanings"])
        self.assertEqual(len(inputs["D7"]["meanings"]), 1)
        first = result["expert_stages"]["D5"]["text"]
        self.assertTrue(all(item["expert_prompt"]["reviewed_prompt"] == first for item in provider.plans))
        self.assertNotIn("private-token", json.dumps(provider.plans))

        def replay(doc):
            record = dict(receipts[0], output_id=fingerprint(doc))
            return verify_planning_generation(doc, record, fingerprint(record), mission_record=mission,
                                              include_review_summary=True)

        checked = replay(result)
        self.assertTrue(checked["full_reviewed"] and checked["diagnostic_reviewed"])
        self.assertEqual(checked["selected_stage"], "D5")
        self.assertEqual(checked["review_summary"]["new"]["calls"], 11)
        self.assertFalse(checked["execution_authority_issued"])
        self.assertNotIn("private-token", json.dumps(checked))
        for key in ("expert_full", "expert_diagnostic", "expert_term_limit"):
            for value in (None, False, 1.0):
                changed = deepcopy(result)
                changed["planning_inputs"][key] = value
                with self.assertRaises(ValueError):
                    replay(changed)
        with self.assertRaisesRegex(ValueError, "Missing planning inputs"):
            replay({k: v for k, v in result.items() if k != "planning_inputs"})

    def test_cli_distinguishes_requested_mode_before_a_provider_call(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            plan, preview, first, output, receipt = (root / x for x in ("plan", "both", "ordinary", "out", "receipt"))
            write_new_json(plan, dict(default_plan(), goal="승인 조건을 검토해"))
            flags = ("--plan-file", str(plan), "--planning-stage", "direction", "--expert-depth", "2", "--max-calls", "8")
            cli(root, "prompt-preview", "--plan-file", plan, "--expert-full", success=False)
            write_new_json(first, cli(root, "prompt-preview", *flags))
            expected = cli(root, "prompt-preview", *flags, "--expert-full")
            write_new_json(preview, expected)
            self.assertEqual((expected["calls"]["minimum"], expected["calls"]["with_repair"]), (8, 8))
            parser = build_parser()
            provider = TwoCandidates("D7")

            def generate(saved, *extra):
                args = parser.parse_args(["planning-brief", *flags, "--output", str(output),
                                          "--expect-preview", str(saved), *extra])
                with redirect_stdout(StringIO()) as stream:
                    args.func(args)
                return json.loads(stream.getvalue())

            with patch("palamedes_planning_brief.provider_from_config", return_value=provider) as create:
                with self.assertRaisesRegex(ValueError, "expected preview"):
                    generate(first, "--expert-full")
                with self.assertRaisesRegex(ValueError, "expected preview"):
                    generate(preview)
                create.assert_not_called()
                self.assertFalse(output.exists())
                saved = generate(preview, "--expert-full")
            self.assertTrue(saved["full_reviewed"])
            self.assertEqual(saved["receipt"]["input_id"], expected["input_id"])
            write_new_json(receipt, saved)
            audit = cli(root, "planning-verify", "--plan-file", plan, "--generation", output,
                        "--receipt", receipt, "--review-summary")
            self.assertTrue(audit["review_summary"]["full"])
            self.assertEqual(audit["selected_stage"], "D5")
            self.assertEqual(audit["call_count"], 8)
