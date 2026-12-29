"""The offline preview must predict the same guidance and call limits as a fresh run."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock

from palamedes_planning_brief import generate_planning_brief, preview_planning_prompt
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.expert_domains import PLANNING, QUANT
from palamedes_sdk.expert_prompt import PromptProfile, Technique
from palamedes_sdk.expert_review import prepare_module_prompt, preview_module_prompt
from palamedes_sdk.modules import Module, run_module
from test_expert_review import StageProvider
from test_palamedes_planning_brief import direction_brief


CLI = Path(__file__).resolve().parents[1] / "palamedes.py"


class Planner:
    def __init__(self, *, repair=False):
        self.stages = StageProvider(repair=repair)
        self.planning_calls = 0

    def stream(self, messages):
        params = json.loads(messages[-1]["content"])
        if "stage" in params:
            result = self.stages(params["stage"], params)
        else:
            self.planning_calls += 1
            result = direction_brief("preview")
        yield json.dumps(result)


class PromptPreviewTests(unittest.TestCase):
    def test_planning_calls_and_receipts_match_all_depths_and_repairs(self):
        for request in ("기획안 작성", "승인 조건을 정해"):
            for depth in (None, 0, 2, 3, 4):
                for repair in (False, True):
                    with self.subTest(request=request, depth=depth, repair=repair):
                        record = {"mission": request}
                        result = preview_planning_prompt(record, expert_depth=depth)
                        self.assertEqual(result["calls"]["reserved"], 2)
                        limit = result["calls"]["with_repair" if repair else "minimum"]
                        provider, receipts = Planner(repair=repair), []
                        generated = generate_planning_brief(record, provider, planning_stage="direction",
                                                            expert_depth=depth, max_calls=limit,
                                                            record=receipts.append)
                        expected = result["review_stages"] + (result["repair_stages"] if repair else [])
                        self.assertEqual(provider.stages.calls, expected)
                        self.assertEqual(provider.planning_calls, 2)
                        self.assertEqual(generated["call_count"], limit)
                        self.assertEqual(len(receipts), 1)
                        for key in ("request_id", "guidance_id", "domain"):
                            self.assertEqual(result[key], receipts[0][key])
                        self.assertEqual(bool(result["guidance"]), request.startswith("승인") and depth != 0)
                        self.assertFalse(result["execution_authority_issued"])

    def test_budget_reports_shortfall_without_approving_any_call(self):
        mission = {"mission": "가설을 검증해"}
        for cap in (0, 5, 6, 7, 8, None):
            with self.subTest(cap=cap):
                args = {"expert_depth": 2, "max_calls": cap}
                report = preview_planning_prompt(mission, **args)["calls"]
                self.assertEqual(report, {
                    "minimum": 6, "with_repair": 8, "reserved": 2, "max_calls": cap,
                    "can_start": cap is None or cap >= 6, "can_cover_repair": cap is None or cap >= 8,
                })
                provider = Planner(repair=True)
                if report["can_cover_repair"]:
                    generate_planning_brief(mission, provider, planning_stage="direction", **args)
                    self.assertEqual(provider.planning_calls, 2)
                else:
                    with self.assertRaisesRegex(ValueError, "budget"):
                        generate_planning_brief(mission, provider, planning_stage="direction", **args)
                    self.assertEqual(provider.planning_calls, 0)
                    self.assertEqual(len(provider.stages.calls), 4 if report["can_start"] else 0)

    def test_preview_does_not_call_host_or_model(self):
        callback = Mock(side_effect=AssertionError("unexpected callback"))
        for module, request in [(collection_module(callback), "데이터 수집을 설계해"),
                                (quant_module(callback), "백테스트를 설계해")]:
            report = preview_module_prompt(module, request, depth=3)
            self.assertEqual(report["calls"]["reserved"], 0)
            self.assertEqual(report["review_stages"], ["D1", "D2", "D3", "D5", "D6"])
            self.assertEqual(report["repair_stages"], ["D7", "D6b"])
            self.assertEqual(report["calls"]["minimum"], 5)
            self.assertEqual(report["calls"]["with_repair"], 7)
            packet = prepare_module_prompt(module, request, StageProvider(), depth=3)
            self.assertEqual(report["guidance"], packet["guidance"])
        callback.assert_not_called()

    def test_profile_and_module_share_domain_checks_and_independent_guidance(self):
        for rows, domains in [([PLANNING[0], PLANNING[0]], ()), (QUANT, ()), (PLANNING, "quant"),
                              ((), ("unknown",)), ([None], ()), (PLANNING, (1,))]:
            with self.assertRaises(ValueError):
                PromptProfile("planning", rows, domains)
            with self.assertRaises(ValueError):
                Module("planning", "1", rows, dict, dict, supporting_domains=domains)
        rows = [Technique("audit", "Sampling", "표본", "Select a sample", "Check coverage", "host")]
        profile = PromptProfile("audit", rows)
        module = Module("audit", "1", rows, lambda *_: {"ok": True}, lambda *_: ("record",))
        rows.clear()
        request = "표본을 검토해"
        report = preview_module_prompt(profile, request)
        self.assertEqual(report, preview_module_prompt(module, request))
        self.assertIsNone(report["calls"]["can_cover_repair"])
        self.assertEqual(report["calls"]["minimum"], 0)
        report["guidance"]["techniques"].clear()
        result = run_module(module, request, {}, record=lambda _: None)
        self.assertEqual(result.receipt["terms"], ["Sampling"])
        self.assertEqual(result.receipt["guidance_id"], report["guidance_id"])

    def test_invalid_parameters_and_explicit_suppression(self):
        module = PromptProfile("quant", QUANT)
        for options in [dict(depth=False), dict(depth=1), dict(depth=3.0), dict(max_calls=True),
                        dict(max_calls=-1), dict(reserved_calls=-1)]:
            with self.assertRaises(ValueError):
                preview_module_prompt(module, "백테스트", **options)
        with self.assertRaises(ValueError):
            preview_module_prompt(module, None, depth=0)
        for mission in (None, [], {}):
            with self.assertRaises(ValueError):
                preview_planning_prompt(mission)
        for options in ({"techniques": ()}, {"expert_depth": 0, "supporting_domains": ("missing",)}):
            report = preview_planning_prompt({"mission": "의사결정"}, **options)
            self.assertEqual(report["guidance"], {})
            self.assertEqual(report["calls"]["minimum"], 2)


class PreviewCliTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.mission = self.root / "mission.json"
        self.request = self.root / "request.txt"
        self.request.write_text("보안표식 데이터 수집, 백테스트, 회귀 검사", encoding="utf-8")
        self.catalog = self.root / "terms.tsv"
        self.catalog.write_text("domain\tterm\tcues\taction\tcheck\tsource\n"
                                "local\tRegression Testing\t회귀 검사\tReplay\tCompare\tDocs\n",
                                encoding="utf-8-sig")

    def cli(self, *args, success=True):
        before = {p: p.read_bytes() for p in self.root.iterdir()}
        proc = subprocess.run(
            [sys.executable, "-B", str(CLI), "prompt-preview", *map(str, args)], cwd=self.root,
            env={"HOME": str(self.root), "PATH": os.defpath, "PYTHONUTF8": "1"},
            text=True, capture_output=True, timeout=15,
        )
        self.assertNotIn("Traceback", proc.stderr)
        self.assertNotIn("보안표식", proc.stdout + proc.stderr)
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.iterdir()})
        if success:
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return json.loads(proc.stdout)
        self.assertNotEqual(proc.returncode, 0)

    def test_structured_mission_matches_sdk_and_ignores_raw_fields(self):
        mission = {"mission": {"goal": "보안표식 재고 수집 체계와 백테스트를 설계해",
                               "non_goals": ["백테스트"], "success_signal": "보안표식",
                               "consequential_choice": "보안표식", "evidence": "가설"}}
        self.mission.write_text(json.dumps(mission), encoding="utf-8")
        report = self.cli("--mission", self.mission, "--expert-depth", "4", "--max-calls", "7",
                          "--expert-domain", "quant", "--expert-domain", "collection")
        self.assertEqual(report, preview_planning_prompt(mission, expert_depth=4, max_calls=7,
                                                         supporting_domains=("quant", "collection")))
        techniques = report["guidance"]["techniques"]
        self.assertEqual([item["term"] for item in techniques], ["Source Capture", "Decision Gate"])
        self.assertEqual(techniques[1]["source_fields"], ["consequential_choice", "success_signal"])
        self.assertFalse(report["calls"]["can_start"])

    def test_offline_profiles_for_independent_modules_and_a_custom_catalog(self):
        for domain, expected in [("quant", "Point-in-Time Analysis"), ("collection", "Source Capture"),
                                 ("local", "Regression Testing")]:
            report = self.cli("--module", domain, "--request-file", self.request,
                              "--expert-catalog", self.catalog, "--expert-depth", "2")
            self.assertEqual([t["term"] for t in report["guidance"]["techniques"]], [expected])
            self.assertEqual(report["calls"]["minimum"], 4)
            self.assertEqual(report["calls"]["with_repair"], 6)
        disabled = self.cli("--module", "collection", "--request-file", self.request, "--expert-depth", "0",
                            "--expert-catalog", "absent")
        self.assertEqual(disabled["guidance"], {})
        self.assertEqual(disabled["calls"]["with_repair"], 0)

    def test_missing_or_incompatible_inputs(self):
        self.mission.write_text("{}", encoding="utf-8")
        for args in [[], ["--mission", self.mission], ["--request-file", self.request],
                     ["--module", "quant", "--mission", self.mission],
                     ["--module", "quant", "--request-file", self.request, "--mission", self.mission],
                     ["--module", "local", "--request-file", self.request],
                     ["--module", "quant", "--request-file", "absent"],
                     ["--module", "quant", "--request-file", self.request, "--max-calls", "-1"],
                     ["--module", "quant", "--request-file", self.request, "--expert-catalog", "absent"]]:
            with self.subTest(args=args):
                self.cli(*args, success=False)
