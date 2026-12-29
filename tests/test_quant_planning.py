"""A verified calculation can accompany the original source claims without becoming one."""

import json
from pathlib import Path
import tempfile
import unittest

from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, preview_planning_prompt, verify_planning_generation
from palamedes_sdk.local_files import write_new_json
from palamedes_sdk.planning_checks import MAX_PLANNING_CONTEXT_CHARS
from palamedes_sdk.quant_planning import comparison_context
from palamedes_sdk.quant_research import comparison_observations, quant_comparison_input
from test_expert_prompt import RecordingProvider
from test_observation_set import cite_all
from test_quant_handoff import cli, inventory


class QuantPlanningTests(unittest.TestCase):
    def setUp(self):
        self.host = inventory()
        self.samples = [self.host.base, self.host.latest, self.host.late]
        self.query = self.host.query
        self.later = dict(self.query, cutoff="2026-01-03T00:00:00.000000001Z")
        self.report = self.host.compare(*self.samples)
        self.pair = comparison_observations(self.report, self.samples, **self.query)
        self.context = comparison_context(self.report, self.samples, evidence=self.pair, **self.query)

    def test_identical_claims_at_different_cutoffs_cannot_reuse_planning_inputs_or_checkpoints(self):
        later = self.host.compare(*self.samples, **self.later)
        self.assertEqual(comparison_observations(later, self.samples, **self.later), self.pair)
        other = comparison_context(later, self.samples, evidence=self.pair, **self.later)
        self.assertNotEqual(json.loads(other)["comparison_receipt_id"], self.report.receipt_id)
        mission = {"mission": "수치 정밀도 오류를 진단해"}
        options = dict(planning_stage="direction", expert_depth=2, supporting_domains=("quant",), evidence=self.pair)
        initial, changed = [preview_planning_prompt(mission, context=c, **options) for c in (self.context, other)]
        self.assertNotEqual(initial["input_id"], changed["input_id"])
        self.assertEqual(initial["guidance"], changed["guidance"])
        steps = [{"text": "criteria"}, {"Decimal Arithmetic": "check the sign"},
                 {"text": "Use Decimal Arithmetic"}, {"pass": True, "issues": []}]
        provider = RecordingProvider(steps)
        claims = self.pair.checked_observations()
        cite_all(provider.payloads[-1], claims)
        receipts, checkpoints = [], []
        generation = generate_planning_brief(mission, provider, context=self.context, record=receipts.append,
                                             review_checkpoint=checkpoints.append, **options)
        for item in provider.inputs[:-2]:
            self.assertNotIn(self.report.receipt_id, json.dumps(item))
            self.assertNotIn("bounded_context", item)
        for item in provider.inputs[-2:]:
            self.assertEqual(item["bounded_context"], self.context)
            self.assertEqual(item["source_observations"], claims)
        self.assertEqual(generation["source_observations"], claims)
        self.assertEqual(receipts[0]["input_id"], initial["input_id"])
        self.assertEqual(provider.calls, 6)
        args = (generation, receipts[0], fingerprint(receipts[0]))
        verify = dict(parents=self.pair.receipts(), mission_record=mission)
        accepted = verify_planning_generation(*args, context=self.context, **verify)
        self.assertTrue(accepted["inputs_checked"] and accepted["context_checked"])
        self.assertFalse(verify_planning_generation(*args, **verify)["inputs_checked"])
        with self.assertRaisesRegex(ValueError, "context"):
            verify_planning_generation(*args, context=other, **verify)
        with self.assertRaises(ValueError):
            preview_planning_prompt(mission, context=other, resume_review=checkpoints[-1], provider=provider, **options)
        self.assertEqual(provider.calls, 6)

    def test_context_is_never_silently_truncated(self):
        metric = "측" * MAX_PLANNING_CONTEXT_CHARS
        samples = [self.host.sample(i, i, metric=metric) for i in (1, 2)]
        query = dict(self.query, metric=metric)
        result = self.host.compare(*samples, **query)
        pair = comparison_observations(result, samples, **query)
        with self.assertRaisesRegex(ValueError, "truncated"):
            comparison_context(result, samples, evidence=pair, **query)

    def test_cli_requires_verified_pair_and_rejects_stale_or_modified_context(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, report, pair, context = (root / name for name in ("input", "report", "pair", "context"))
            verify = ("quant-verify", "--input", source, "--report", report)
            check = (*verify, "--evidence", pair, "--context-file", context)
            export = (*verify, "--evidence", pair, "--export-context", context)
            write_new_json(source, quant_comparison_input(self.samples, **self.query))
            cli(root, "quant-compare", "--input", source, "--output", report)
            cli(root, *verify, "--export-evidence", pair, "--export-context", context, success=False)
            self.assertFalse(context.exists() or pair.exists())
            cli(root, *verify, "--export-evidence", pair)
            published = cli(root, *export)
            self.assertTrue(published["context_exported"] and published["evidence_checked"])
            self.assertNotIn("calculation", published)
            cli(root, *export, success=False)
            self.assertEqual(context.read_text(encoding="utf-8"), self.context)
            self.assertTrue(cli(root, *check)["context_checked"])
            later_input, later_report = root / "later-input", root / "later-report"
            write_new_json(later_input, quant_comparison_input(self.samples, **self.later))
            cli(root, "quant-compare", "--input", later_input, "--output", later_report)
            later = ("quant-verify", "--input", later_input, "--report", later_report, "--evidence", pair)
            self.assertTrue(cli(root, *later)["evidence_checked"])
            cli(root, *later, "--context-file", context, success=False)
            data = json.loads(self.context)
            data["calculation"]["difference"] = "6"
            for changed in (json.dumps(data, indent=2, sort_keys=True) + "\n", "private-token", self.context + " "):
                context.write_text(changed, encoding="utf-8")
                cli(root, *check, success=False)
