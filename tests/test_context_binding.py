"""Verify context against a trusted producer before preview, generation, resume and replay."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from palamedes import build_parser
from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, preview_planning_prompt, verify_planning_generation
from palamedes_sdk.context_binding import context_binding, require_context_binding
from palamedes_sdk.local_files import write_new_json
from palamedes_sdk.modules import Observation, ObservationSet, SourcePolicy
from palamedes_sdk.planning_checks import MAX_PLANNING_CONTEXT_CHARS
from palamedes_sdk.quant_planning import comparison_context
from palamedes_sdk.quant_research import comparison_observations, quant_comparison_input
from palamedes_sdk.storage_reconciliation import check_storage_snapshot, storage_snapshot
from test_expert_prompt import RecordingProvider
from test_observation_set import cite_all
from test_planning_evidence import local_observation
from test_quant_handoff import cli, inventory
from test_required_sources import ALLOWED, REQUIRED
from test_storage_reconciliation import CUTOFF, PRIVATE, as_observation, assessment


class ContextBindingTests(unittest.TestCase):
    def setUp(self):
        host = inventory()
        self.samples = [host.base, host.latest, host.late]
        self.query = host.query
        result = host.compare(*self.samples)
        self.pair = comparison_observations(result, self.samples, **self.query)
        self.text = comparison_context(result, self.samples, evidence=self.pair, **self.query)
        later = dict(self.query, cutoff="2026-01-03T00:00:00.000000001Z")
        self.other = comparison_context(host.compare(*self.samples, **later), self.samples, evidence=self.pair, **later)
        self.expected = context_binding("quant", self.text, self.pair)
        self.mission = {"mission": "수치 정밀도 오류를 검토해"}
        self.options = dict(context=self.text, expected_context_binding=self.expected, evidence=self.pair,
                            planning_stage="direction")
        self.reversed = ObservationSet(self.pair.observations[::-1])

    def test_single_source_and_invalid_inputs(self):
        result = local_observation()
        item = Observation.from_dict(result.export_observation())
        text = "A" * MAX_PLANNING_CONTEXT_CHARS
        expected = context_binding("inventory", text, item)
        require_context_binding(expected, text, result)
        for bad in (None, 1, "", " ", text + "x"):
            with self.assertRaises(ValueError):
                context_binding("inventory", bad, result)
        for bad in (None, {}, 1, "inventory", ":", expected + "0", "other:" + expected.split(":")[1]):
            with self.assertRaises(ValueError):
                require_context_binding(bad, text, item)
        for bad in ("", None, "missing", " inventory"):
            with self.assertRaises(ValueError):
                context_binding(bad, text, item)
        item.observation["statement"] = "Unrecorded statement"
        with self.assertRaises(ValueError):
            require_context_binding(expected, text, item)

    def test_first_preview_and_generation_reject_mixed_files_without_calls(self):
        late = self.samples[-1]
        extra = as_observation(late.evidence, parents=[late.collection_receipt])
        more = ObservationSet((*self.pair.observations, extra))
        provider = RecordingProvider([])
        for changed in (dict(context=self.other), dict(context=self.text.rstrip()),
                        dict(context=self.text.replace("current - baseline", "current + baseline")),
                        dict(evidence=None), dict(evidence=self.pair.observations[0]), dict(evidence=more),
                        dict(evidence=self.reversed), dict(expected_context_binding=False)):
            options = dict(self.options, **changed)
            with self.assertRaisesRegex(ValueError, "binding"):
                preview_planning_prompt(self.mission, **options)
            with self.assertRaisesRegex(ValueError, "binding"):
                generate_planning_brief(self.mission, provider, **options)
        self.assertFalse(provider.inputs)

    def test_direct_quant_evidence_can_be_joined_with_independent_storage(self):
        data = storage_snapshot(assessment(), **PRIVATE)
        storage = as_observation(check_storage_snapshot(data, cutoff=CUTOFF, share=True, record=lambda _: None))
        first, last = self.pair.observations
        full = ObservationSet((first, storage, last))
        self.assertEqual(self.expected, context_binding("quant", self.text, full))
        policy = SourcePolicy(ALLOWED, required_domains=REQUIRED)
        with self.assertRaisesRegex(ValueError, "required.*collection"):
            preview_planning_prompt(self.mission, source_policy=policy, **self.options)
        with self.assertRaisesRegex(ValueError, "direct"):
            context_binding("collection", self.text, self.pair)
        options = dict(self.options, evidence=full, source_policy=policy, expert_depth=0)
        preview = preview_planning_prompt(self.mission, **options)
        self.assertTrue(preview["context_binding_checked"])
        self.assertEqual(preview["context_binding"], self.expected)
        self.assertNotIn(json.loads(self.text)["comparison_receipt_id"], json.dumps(preview))
        provider = RecordingProvider([])
        cite_all(provider.payloads[-1], full.checked_observations())
        records = []
        result = generate_planning_brief(self.mission, provider, record=records.append, **options)
        self.assertTrue(all(p["bounded_context"] == self.text for p in provider.inputs))
        self.assertNotIn(self.expected, json.dumps(provider.inputs))
        self.assertEqual(provider.calls, 2)
        self.assertEqual(records[0]["input_id"], preview["input_id"])
        args = result, records[0], fingerprint(records[0])
        checks = dict(parents=full.receipts(), context=self.text, source_policy=policy, mission_record=self.mission)
        self.assertNotIn("context_binding_checked", verify_planning_generation(*args, **checks))
        checks.update(expected_context_binding=self.expected)
        report = verify_planning_generation(*args, **checks)
        for flag in ("context_binding_checked", "context_checked", "inputs_checked", "source_policy_checked"):
            self.assertTrue(report[flag])
        for changed in (dict(mission_record=None), dict(context=None), dict(context=self.other),
                        dict(expected_context_binding=context_binding("quant", self.text, self.reversed)),
                        dict(expected_context_binding=context_binding("quant", self.other, self.pair))):
            with self.assertRaises(ValueError):
                verify_planning_generation(*args, **dict(checks, **changed))

    def test_removed_or_changed_binding_cannot_reuse_a_checkpoint_with_identical_statements(self):
        options = dict(self.options, expert_depth=2, supporting_domains=("quant",))
        steps = [{"text": "criteria"}, {"Decimal Arithmetic": "check"},
                 {"text": "Check Decimal Arithmetic"}, {"pass": True, "issues": []}]
        provider = RecordingProvider(steps)
        cite_all(provider.payloads[-1], self.pair.checked_observations())
        states = []
        generate_planning_brief(self.mission, provider, review_checkpoint=states.append, **options)
        self.assertEqual(len(states), 4)
        self.assertNotIn(self.expected, json.dumps(provider.inputs))
        wire = self.pair.to_dict()
        item = wire["observations"][0]
        item["receipt"]["version"] = "later"
        item["receipt_id"] = fingerprint(item["receipt"])
        later = ObservationSet.from_dict(wire)
        self.assertEqual(later.checked_observations(), self.pair.checked_observations())
        changed = context_binding("quant", self.text, later)
        self.assertNotEqual(changed, self.expected)
        for checkpoint in states:
            replay = dict(options, provider=provider, resume_review=checkpoint)
            preview = preview_planning_prompt(self.mission, **replay)
            self.assertTrue(preview["context_binding_checked"])
            for override in (dict(expected_context_binding=None), dict(evidence=later),
                             dict(evidence=later, expected_context_binding=changed)):
                with self.assertRaises(ValueError):
                    preview_planning_prompt(self.mission, **dict(replay, **override))
                with self.assertRaises(ValueError):
                    generate_planning_brief(self.mission, **dict(replay, **override))
        self.assertEqual(provider.calls, 6)

    def test_cli_checks_before_provider_setup_and_against_saved_direct_parents(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            src, report, pair, text, mission, preview, output, receipt = (
                root / f for f in ("input", "report", "pair", "text", "mission", "preview", "result", "receipt"))
            write_new_json(src, quant_comparison_input(self.samples, **self.query))
            write_new_json(mission, self.mission)
            cli(root, "quant-compare", "--input", src, "--output", report)
            verify = ("quant-verify", "--input", src, "--report", report)
            self.assertNotIn("context_binding", cli(root, *verify, "--export-evidence", pair))
            check = (*verify, "--evidence", pair)
            self.assertEqual(cli(root, *check, "--export-context", text)["context_binding"], self.expected)
            self.assertEqual(cli(root, *check, "--context-file", text)["context_binding"], self.expected)
            binding = ("--expect-context-binding", self.expected)
            inputs = ("--mission", mission, "--evidence", pair, "--context-file", text)
            plan = (*inputs, "--planning-stage", "direction", "--expert-depth", "0")
            shown = cli(root, "prompt-preview", *plan, *binding)
            write_new_json(preview, shown)
            self.assertTrue(shown["context_binding_checked"])
            cli(root, "prompt-preview", "--module", "quant", "--request-file", text, *binding, success=False)
            parser = build_parser()

            def generate(*extra):
                args = parser.parse_args(["planning-brief", *map(str, plan), "--output", str(output), *map(str, extra)])
                stream = StringIO()
                with redirect_stdout(stream):
                    args.func(args)
                return json.loads(stream.getvalue())

            provider = RecordingProvider([])
            cite_all(provider.payloads[-1], self.pair.checked_observations())
            with patch("palamedes_planning_brief.provider_from_config", return_value=provider) as create:
                text.write_text(self.other, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "binding"):
                    generate(*binding)
                text.write_text(self.text, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "expected preview"):
                    generate("--expect-preview", preview)
                create.assert_not_called()
                self.assertFalse(output.exists())
                summary = generate(*binding, "--expect-preview", preview)
            self.assertTrue(summary["context_binding_checked"])
            write_new_json(receipt, summary)
            recheck = ("planning-verify", "--generation", output, "--receipt", receipt, *inputs)
            self.assertTrue(cli(root, *recheck, *binding)["context_binding_checked"])
            wrong = context_binding("quant", self.other, self.pair)
            cli(root, *recheck, "--expect-context-binding", wrong, success=False)
