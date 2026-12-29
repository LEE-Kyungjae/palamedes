"""A resume preview must describe the actual validated prefix and its remaining cost."""

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, preview_planning_prompt, write_generation
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.expert_prompt import PromptProfile
from palamedes_sdk.expert_review import prepare_module_prompt, preview_module_prompt
import test_expert_cli
from test_expert_review import StageProvider
from test_quant_handoff import cli
from test_review_term_limit import DOMAINS, REQUEST, NarrowingProvider


class ResumePreviewTests(unittest.TestCase):
    def test_every_planning_prefix_before_and_after_the_first_verdict(self):
        mission = {"mission": REQUEST, "private": "private-token"}
        settings = dict(planning_stage="direction", expert_depth=4, expert_term_limit=1,
                        expert_diagnostic=True, supporting_domains=DOMAINS, context="private-path")
        ordinary = "D1 D2 D2b D3 D4 D5 D6".split()
        repair = ["D7", "D6b"]
        for failed in (False, True):
            saved = []
            stages = ordinary + (repair if failed else [])
            generation = generate_planning_brief(mission, NarrowingProvider(repair=failed),
                                                  review_checkpoint=saved.append, **settings)
            self.assertEqual(len(saved), len(stages))
            for n, state in enumerate(saved, 1):
                with self.subTest(failed=failed, length=n):
                    initial = deepcopy(state)
                    provider = NarrowingProvider(repair=failed)
                    opts = dict(settings, resume_review=state, provider=provider)
                    floor = len(ordinary) + 2 + (2 if failed and n >= len(ordinary) else 0)
                    ceiling = len(ordinary) + 2 + (2 if failed or n < len(ordinary) else 0)
                    for limit in (floor - 1, floor, ceiling, None):
                        preview = preview_planning_prompt(mission, max_calls=limit, **opts)
                        self.assertNotIn("private-", json.dumps(preview))
                        calls = preview["calls"]
                        self.assertEqual((calls["minimum"], calls["with_repair"]), (floor, ceiling))
                        self.assertEqual(calls["can_start"], limit is None or limit >= floor)
                        resume = preview["review_resume"]
                        self.assertEqual(resume["checkpoint_id"], state["checkpoint_id"])
                        self.assertEqual(resume["reused_stages"], stages[:n])
                        self.assertEqual(resume["pending_stages"], stages[n:floor - 2])
                        self.assertEqual(resume["optional_stages"], repair if n < len(ordinary) else [])
                        self.assertEqual((resume["minimum_new_calls"], resume["maximum_new_calls"]),
                                         (floor - n, ceiling - n))
                    self.assertEqual(state, initial)
                    self.assertEqual((provider.calls, provider.plans), ([], []))
                    plan = generate_planning_brief(mission, **opts)
                    self.assertEqual(plan["planning_brief"], generation["planning_brief"])
                    self.assertEqual(provider.calls, stages[n:])
                    self.assertEqual(len(provider.plans), 2)
                    self.assertEqual(plan["review_resume"]["new_calls"], len(stages) + 2 - n)

    def test_collection_and_quant_preview_check_module_scope_and_request(self):
        callback = Mock(side_effect=AssertionError("Unexpected data access"))
        for module, request in ((collection_module(callback), "원본 수집을 개선해"),
                                (quant_module(callback), "백테스트 절차를 개선해")):
            saved = []
            prepare_module_prompt(module, request, StageProvider(repair=True), depth=2, checkpoint=saved.append)
            profile = PromptProfile(module.domain, module.techniques)
            after_first = saved[3]
            preview = preview_module_prompt(module, request, depth=2, resume=after_first, max_calls=5)
            self.assertEqual(preview["review_resume"]["pending_stages"], ["D7", "D6b"])
            self.assertFalse(preview["calls"]["can_start"])
            self.assertEqual(preview, preview_module_prompt(profile, request, depth=2, resume=after_first,
                                                           max_calls=5, module_version=module.version))
            for source, text, options in ((profile, request, {}), (profile, request, {"module_version": "9"}),
                                          (module, request, {"module_version": "9"}), (module, request + "!", {})):
                with self.assertRaises(ValueError):
                    preview_module_prompt(source, text, depth=2, resume=after_first, **options)
            with TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "request").write_text(request, encoding="utf-8")
                write_generation(root / "state", after_first)
                args = ("prompt-preview", "--module", module.domain, "--request-file", "request",
                        "--expert-depth", "2", "--max-calls", "5", "--resume-review", "state")
                self.assertEqual(preview, cli(root, *args, "--module-version", module.version))
                cli(root, *args, success=False)
                cli(root, *args, "--provider", "codex", "--module-version", module.version, success=False)
        callback.assert_not_called()

    def test_replaying_invalid_replies_and_final_failure_does_not_expose_private_issues(self):
        module = quant_module(Mock())
        request = "백테스트 방법을 검토해"
        valid, failed = [], []
        prepare_module_prompt(module, request, StageProvider(), depth=2, checkpoint=valid.append)
        bad = deepcopy(valid[-1])
        bad["steps"][1]["inputs_id"] = "0" * 64
        bad["checkpoint_id"] = fingerprint({k: v for k, v in bad.items() if k != "checkpoint_id"})

        def reject(stage, inputs):
            if stage.startswith("D6"):
                return {"pass": False, "issues": ["private-token"]}
            return StageProvider()(stage, inputs)
        with self.assertRaisesRegex(ValueError, "failed review"):
            prepare_module_prompt(module, request, reject, depth=2, checkpoint=failed.append)
        for state in (bad, failed[-1], {}, False):
            with self.assertRaises(ValueError) as caught:
                preview_module_prompt(module, request, resume=state, depth=2)
            self.assertNotIn("private-token", str(caught.exception))
        done = preview_module_prompt(module, request, depth=2, resume=valid[-1])
        self.assertEqual(done["review_resume"]["maximum_new_calls"], 0)
        self.assertIsNone(done["calls"]["can_cover_repair"])
        with self.assertRaises(ValueError):
            preview_module_prompt(module, request, resume=valid[-1], depth=0)

    def test_cli_guards_the_resume_preview_and_does_not_consume_a_response(self):
        host = test_expert_cli.ExpertCliTests()
        host.setUp()
        self.addCleanup(host.doCleanups)
        steps, expected = host.root / "first", host.root / "preview"
        flags = ("--expert-depth", "2", "--expert-domain", "quant")
        host.responses[:0] = [{"text": "private-token"}, {"Point-in-Time Analysis": "test cutoff"},
                              {"text": "missing term"}, {"pass": True, "issues": []},
                              {"text": "Use Point-in-Time Analysis"}, {"pass": True, "issues": []}]
        host.cli(*flags, "--review-checkpoints", steps, "--max-calls", "7", success=False)
        snapshot = {p.name: p.read_bytes() for p in steps.iterdir()}
        config = ("--provider", "openai-compatible", "--model", "test", "--provider-base-url", host.endpoint,
                  "--provider-api-key-env", "PALAMEDES_TEST_KEY")
        resume = (*flags, "--resume-review", steps / "04-D6.json")
        preview = ("prompt-preview", "--mission", host.mission, "--planning-stage", "direction", *config)
        report = cli(host.root, *preview, *resume, "--max-calls", "8")
        self.assertNotIn(host.endpoint, str(report))
        self.assertEqual(report["review_resume"]["minimum_new_calls"], 4)
        self.assertTrue(report["calls"]["can_start"])
        self.assertFalse(cli(host.root, *preview, *resume, "--max-calls", "7")["calls"]["can_start"])
        for wrong in (("--model", "another"), ("--planning-stage", "approval"), ("--expert-depth", "3")):
            cli(host.root, *preview, *resume, *wrong, success=False)
        write_generation(expected, report)
        guarded = ("--expect-preview", expected, "--max-calls", "8")
        host.cli(*flags, *guarded, success=False)
        host.cli(*flags, *guarded, "--resume-review", steps / "03-D5.json", success=False)
        self.assertEqual(len(host.calls), 4)
        self.assertFalse(host.output.exists())
        result = host.cli(*resume, *guarded)
        self.assertEqual(result["review_resume"]["new_calls"], 4)
        self.assertEqual(len(host.calls), 8)
        self.assertTrue(host.verify_saved(result)["inputs_checked"])
        self.assertEqual(snapshot, {p.name: p.read_bytes() for p in steps.iterdir()})
