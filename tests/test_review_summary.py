"""Reproduce the choices and usage of a saved review without running a provider."""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, verify_planning_generation
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.expert_review import prepare_module_prompt
from palamedes_sdk.modules import run_module
from palamedes_sdk.review_summary import summarize_module_prompt
import test_module_contract
from test_quant_handoff import cli
from test_review_term_limit import CAPTURE, DOMAINS, GATE, REQUEST, TIME, NarrowingProvider


def saved(data):
    return json.loads(json.dumps(data, sort_keys=True))


class ReviewSummaryTests(unittest.TestCase):
    def setUp(self):
        self.records = []
        self.mission = dict(mission=REQUEST, note="private-token")
        self.settings = dict(planning_stage="direction", supporting_domains=DOMAINS, record=self.records.append)

    def verify(self, generation, *, summary=True):
        receipt = self.records[-1]
        return verify_planning_generation(saved(generation), receipt, fingerprint(receipt),
                                          mission_record=self.mission, include_review_summary=summary)

    def test_replay_every_checkpoint_and_distinguish_missed_terms_from_reviewer_issues(self):
        settings = dict(self.settings, expert_depth=4, expert_term_limit=1, expert_diagnostic=True, max_calls=11)
        checkpoints = []
        original = generate_planning_brief(self.mission, NarrowingProvider(repair=True),
                                           review_checkpoint=checkpoints.append, **settings)
        all_stages = "D1 D2 D2b D3 D4 D5 D6 D7 D6b draft revision".split()
        self.assertEqual(len(checkpoints), 9)
        regular = self.verify(original, summary=False)
        detailed = self.verify(original)
        result = detailed.pop("review_summary")
        self.assertEqual(regular, detailed)
        self.assertEqual((result["reviewed"], result["diagnostic"], result["depth"]), (True, True, 4))
        self.assertEqual((result["requested_depth"], result["max_calls"]), (4, 11))
        self.assertEqual(result["review_stages"], all_stages[:-2])
        self.assertEqual(result["candidate_terms"], self.records[0]["terms"])
        self.assertEqual(set(result["omitted_terms"]), {GATE, CAPTURE})
        self.assertEqual(result["selected_terms"], [TIME])
        self.assertEqual(result["candidates"]["D5"], {
            "review": "D6", "provider_passed": True, "issue_count": 0, "missing_terms": [TIME],
        })
        self.assertEqual(result["candidates"]["D7"]["missing_terms"], [])
        self.assertEqual(result["selected_stage"], "D7")
        self.assertTrue(result["stage_fingerprints_checked"])
        self.assertFalse(result["execution_authority_issued"])
        for count, checkpoint in enumerate(checkpoints, 1):
            with self.subTest(prefix=count):
                provider = NarrowingProvider(repair=True)
                result = generate_planning_brief(self.mission, provider, resume_review=saved(checkpoint), **settings)
                report = self.verify(result)
                summary = report["review_summary"]
                new = len(provider.calls) + len(provider.plans)
                self.assertEqual((report["call_count"], new), (11, 11 - count))
                self.assertEqual([c["stage"] for c in summary["calls"]], all_stages)
                self.assertEqual([c["reused"] for c in summary["calls"]], [True] * count + [False] * new)
                self.assertEqual((summary["new"]["calls"], summary["new"]["total_tokens"]), (new, 10 * new))
                self.assertEqual((summary["reused"]["calls"], summary["reused"]["total_tokens"]),
                                 (count, 10 * count))
                self.assertNotIn("private-token", json.dumps(summary))

    def test_skipped_and_local_reviews_never_invent_usage_or_evaluations(self):
        for depth, request in ((0, REQUEST), (None, REQUEST), (4, "기법 없이 정리")):
            self.mission = dict(mission=request)
            provider = NarrowingProvider()
            provider.last_usage = {}
            original = generate_planning_brief(self.mission, provider, expert_depth=depth, **self.settings)
            summary = self.verify(original)["review_summary"]
            self.assertFalse(summary["reviewed"])
            self.assertIsNone(summary["selected_stage"])
            self.assertEqual(summary["requested_depth"], depth)
            self.assertIsNone(summary["depth"])
            self.assertFalse(summary["candidates"])
            self.assertEqual(bool(summary["selected_terms"]), depth is None)
            self.assertEqual(summary["new"], dict(calls=2, unreported_calls=2, known_tokens=None, total_tokens=None))
            self.assertEqual(summary["reused"]["total_tokens"], 0)
            self.assertEqual([call["total_tokens"] for call in summary["calls"]], [None, None])

    def test_legacy_receipt_replays_steps_without_claiming_individual_fingerprints(self):
        result = generate_planning_brief(self.mission, NarrowingProvider(), expert_depth=2, **self.settings)
        del result["expert_review"], result["provider_usage_id"], result["planning_inputs"]
        self.records[-1].update(version="1", output_id=fingerprint(result))
        summary = self.verify(result)["review_summary"]
        self.assertEqual(summary["review_stages"], ["D1", "D2", "D5", "D6"])
        self.assertEqual((summary["selected_stage"], summary["depth"]), ("D5", 2))
        self.assertNotIn("requested_depth", summary)
        self.assertNotIn("max_calls", summary)
        self.assertFalse(summary["stage_fingerprints_checked"])

    def test_partial_usage_on_resumed_planning_steps(self):
        provider, checkpoints = NarrowingProvider(), []
        provider.last_usage = {"prompt_tokens": 3, "cached_input_tokens": 2, "private-token": 90}
        generate_planning_brief(self.mission, provider, expert_depth=2, review_checkpoint=checkpoints.append,
                                **self.settings)
        for count, checkpoint in enumerate(checkpoints, 1):
            with self.subTest(prefix=count):
                provider = NarrowingProvider()
                provider.last_usage = {"completion_tokens": 4}
                result = generate_planning_brief(self.mission, provider, expert_depth=2,
                                                 resume_review=saved(checkpoint), **self.settings)
                original = deepcopy(result)
                summary = self.verify(result)["review_summary"]
                self.assertEqual(summary["token_bounds"], {
                    "new": dict(lower_bound_tokens=4 * (6 - count), partial_calls=6 - count, missing_calls=0),
                    "reused": dict(lower_bound_tokens=3 * count, partial_calls=count, missing_calls=0),
                })
                self.assertIsNone(summary["new"]["total_tokens"])
                self.assertIsNone(summary["reused"]["total_tokens"])
                self.assertNotIn("private-token", json.dumps(summary))
                self.assertEqual(result, original)

    def test_combined_provider_counts_and_missing_totals_are_distinct(self):
        usage = [
            {"input_tokens": 3, "output_tokens": 4, "cached_input_tokens": 3},
            {"prompt_tokens": 1, "completion_tokens": 4, "private-token": 7},
            {"total_tokens": 11, "input_tokens": 3, "output_tokens": 4},
            {"total_tokens": 0}, {"total_tokens": True}, {"input_tokens": -2, "output_tokens": 4},
        ]
        provider = NarrowingProvider()
        original = generate_planning_brief(self.mission, provider, expert_depth=2, **self.settings)
        original.update(provider_usage=usage, provider_usage_id=fingerprint(usage))
        self.records[-1]["output_id"] = fingerprint(original)
        summary = self.verify(original)["review_summary"]
        self.assertEqual([c["total_tokens"] for c in summary["calls"]], [7, 5, 11, 0, None, None])
        self.assertEqual(summary["new"], dict(calls=6, unreported_calls=2, known_tokens=23, total_tokens=None))
        self.assertEqual(summary["token_bounds"]["new"],
                         dict(lower_bound_tokens=27, partial_calls=1, missing_calls=1))
        self.assertNotIn("private-token", json.dumps(summary))
        for invalid in (1, None, "false", {}):
            with self.assertRaises(ValueError):
                self.verify(original, summary=invalid)

    def test_cli_checks_a_saved_review_without_disclosing_the_critique_or_writing_files(self):
        class PrivateReviewer(NarrowingProvider):
            def __call__(self, stage, data):
                if stage == "D6":
                    return {"pass": False, "issues": ["private-token", "private-path"]}
                return super().__call__(stage, data)

        provider = PrivateReviewer()
        provider.last_usage = dict(input_tokens=3, output_tokens=2, notes="private-token")
        original = generate_planning_brief(self.mission, provider, expert_depth=3, **self.settings)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            receipt = self.records[-1]
            for key, data in (("generation", original), ("mission", self.mission),
                              ("summary", dict(receipt=receipt, receipt_id=fingerprint(receipt)))):
                (root / key).write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
            args = ("planning-verify", "--generation", "generation", "--receipt", "summary", "--mission", "mission")
            before = {p.name: p.read_bytes() for p in root.iterdir()}
            expected = cli(root, *args)
            detailed = cli(root, *args, "--review-summary")
            summary = detailed.pop("review_summary")
            self.assertEqual(detailed, expected)
            self.assertNotIn("review_summary", expected)
            self.assertEqual(summary, self.verify(original)["review_summary"])
            self.assertEqual(summary["candidates"]["D5"], {
                "review": "D6", "provider_passed": False, "issue_count": 2, "missing_terms": [],
            })
            self.assertEqual(summary["selected_stage"], "D7")
            self.assertEqual(before, {p.name: p.read_bytes() for p in root.iterdir()})
            for key in ("provider_usage", "expert_stages"):
                changed = deepcopy(original)
                if key == "provider_usage":
                    changed[key][1]["input_tokens"] += 1
                else:
                    changed[key]["D6"]["issues"].pop()
                adjusted = dict(receipt, output_id=fingerprint(changed))
                (root / "summary").write_text(json.dumps(dict(receipt=adjusted, receipt_id=fingerprint(adjusted))))
                (root / "generation").write_text(json.dumps(changed))
                self.assertTrue(cli(root, *args, "--review-summary", success=False))

    def test_module_packets_require_the_matching_result_and_never_infer_new_calls(self):
        host = test_module_contract.CaptureTests()
        host.setUp()
        previous = None
        for module, request, inputs, term in (
            (collection_module(host.verify_link), "원본 수집과 중복 수집", dict(capture=host.capture, artifact=host.artifact),
             CAPTURE),
            (quant_module(host.from_capture), "백테스트와 브라이어 점수", dict(row=host.row, cutoff=host.cutoff), TIME),
        ):
            reviewer = NarrowingProvider(choice={"terms": [term]}, repair=True)
            packet = saved(prepare_module_prompt(module, request, reviewer, depth=3, term_limit=1, diagnostic=True))
            before = deepcopy(packet)
            report = summarize_module_prompt(module, request, packet)
            self.assertFalse(report["outcome_checked"])
            self.assertEqual(report["review_stages"], reviewer.calls)
            self.assertEqual(report["selected_terms"], [term])
            self.assertEqual(len(report["omitted_terms"]), 1)
            self.assertNotIn("calls", report)
            previous = run_module(module, request, inputs, parent=previous, prepared_prompt=packet,
                                  record=host.records.append)
            verified = summarize_module_prompt(module, request, packet, outcome=previous)
            self.assertEqual(verified, dict(report, outcome_checked=True))
            self.assertEqual(packet, before)
            for text in (request, packet["prompt"], host.artifact["storage_uri"], host.row["claim"]):
                self.assertNotIn(text, json.dumps(verified, ensure_ascii=False))
            broken = deepcopy(previous)
            broken.output.clear()
            with self.assertRaises(ValueError):
                summarize_module_prompt(module, request, packet, outcome=broken)
            with self.assertRaises(ValueError):
                summarize_module_prompt(module, request + " extra", packet)
            packet["review"]["candidates"]["D5"]["missing_terms"] = []
            with self.assertRaises(ValueError):
                summarize_module_prompt(module, request, packet)
