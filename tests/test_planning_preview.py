"""Provider-free planning previews bind the same private inputs as execution."""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from palamedes import build_parser
from palamedes_evidence_bundle import LANE_CAPS, MAX_TEXT_CHARS
from palamedes_observe import fingerprint
from palamedes_planning_brief import (
    generate_planning_brief, preview_planning_prompt, verify_planning_generation, write_generation,
)
from palamedes_sdk.modules import Observation, ObservationSet, SourcePolicy, prepare_observation_inputs
from test_expert_prompt import RecordingProvider
from test_observation_set import cite_all, example_set, projected
from test_planning_evidence import local_observation
from test_quant_handoff import cli
from test_source_policy import produce


class PlanningPreviewTests(unittest.TestCase):
    def test_execution_and_replay_match_live_and_exported_inputs(self):
        mission = {"mission": "승인 조건을 검토해", "extra": "private-token"}
        context = "private-context"
        outcome = local_observation("private-statement")
        saved = Observation.from_dict(outcome.export_observation())
        policy = SourcePolicy((("inventory", "1"),))
        for evidence in (None, outcome, saved, example_set()):
            with self.subTest(kind=type(evidence).__name__):
                options = dict(evidence=evidence, source_policy=policy if evidence else None, max_calls=6,
                               planning_stage="direction", context=context, expert_depth=2,
                               expert_term_limit=1, expert_diagnostic=True)
                report = preview_planning_prompt(mission, **options)
                provider = RecordingProvider([{"text": "criteria"}, {"Decision Gate": "test"},
                                              {"text": "Use a Decision Gate"}, {"pass": True, "issues": []}])
                records, parents = [], []
                if isinstance(evidence, ObservationSet):
                    sources, parents = evidence.checked_observations(), evidence.receipts()
                elif evidence is not None:
                    sources, parents = [evidence.checked_observation()], [evidence.receipt]
                else:
                    sources = []
                if sources:
                    cite_all(provider.payloads[-1], sources)
                result = generate_planning_brief(mission, provider, record=records.append, **options)
                receipt, = records
                for key in ("request_id", "input_id", "guidance_id", "parent_ids" if len(sources) > 1 else "parent_id"):
                    self.assertEqual(report[key], receipt[key])
                self.assertEqual(report["source_count"], len(sources))
                self.assertEqual(result["planning_inputs"]["input_id"], report["input_id"])
                self.assertEqual(report["calls"]["minimum"], provider.calls)
                self.assertNotIn("private-", json.dumps(report, ensure_ascii=False))
                self.assertFalse(report["execution_authority_issued"])
                checked = verify_planning_generation(result, receipt, fingerprint(receipt), parents=parents,
                                                     mission_record=mission, context=context,
                                                     source_policy=options["source_policy"])
                self.assertTrue(checked["inputs_checked"])

    def test_origin_and_policy_have_separate_identities_from_projected_inputs(self):
        one = produce("quant", "2", "private-token")
        two = produce("quant", "3", "private-token")
        pairs = (("quant", "2"), ("quant", "3"))

        def preview(item, allowed):
            return preview_planning_prompt({"mission": "선택"}, evidence=item, source_policy=SourcePolicy(allowed))

        first, second = preview(one, pairs), preview(two, pairs)
        self.assertEqual(first["input_id"], second["input_id"])
        self.assertNotEqual(first["parent_id"], second["parent_id"])
        self.assertNotIn("private-token", json.dumps(first))
        self.assertEqual(first, preview(one, pairs[::-1]))
        self.assertNotEqual(first["source_policy_id"], preview(one, pairs[:1])["source_policy_id"])
        for evidence in (None, two, ObservationSet((one, produce("quant", "3", "another")))):
            with self.assertRaisesRegex(ValueError, "upstream"):
                preview(evidence, pairs[:1])

    def test_bad_sources_fail_even_with_no_guidance(self):
        broken = example_set()
        broken.observations[1].parents[0]["status"] = "rejected"
        changed = local_observation()
        changed.output["internal"] = "different"
        limit = LANE_CAPS["knowledge"]
        oversized = ObservationSet(tuple(projected(str(i), "one") for i in range(limit + 1)))
        multibyte = ObservationSet(tuple(projected(str(i), "조" * MAX_TEXT_CHARS) for i in range(limit)))
        for bad in (dict(evidence=broken), dict(evidence=changed), dict(evidence=oversized),
                    dict(evidence=multibyte), dict(evidence=local_observation("a" * (MAX_TEXT_CHARS + 1))),
                    dict(evidence=local_observation(fields=None)), dict(evidence={}), dict(context=3),
                    dict(plan_scale="other"), dict(planning_stage=False), dict(source_policy=False)):
            with self.subTest(keys=list(bad)), self.assertRaises(ValueError):
                preview_planning_prompt({"mission": "기획"}, expert_depth=0, **bad)

    def test_snapshot_and_public_binding_do_not_share_private_fields(self):
        inputs = {"nested": {"values": [1, 2]}}
        evidence = example_set()
        snapshot, public = prepare_observation_inputs(inputs, evidence=evidence)
        expected = deepcopy(snapshot)
        inputs["nested"]["values"].clear()
        evidence.observations[0].observation.clear()
        self.assertEqual(snapshot, expected)
        self.assertEqual(public, dict(input_id=fingerprint(expected), source_count=2,
                                      parent_ids=[item.receipt_id for item in evidence.observations]))
        for bad in (None, [], {"upstream": {}}, {"k": float("inf")}, {1: True}):
            with self.assertRaises(ValueError):
                prepare_observation_inputs(bad)


class PlanningPreviewCliTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.mission = self.root / "mission.json"
        write_generation(self.mission, {"mission": "기획", "other": "private-token"})
        self.source = self.root / "source.json"
        result = local_observation("private-token")
        write_generation(self.source, vars(result))
        self.args = ("--mission", self.mission, "--evidence", self.source)

    def test_offline_preview_and_rejections_leave_files_unchanged(self):
        def files():
            return {f.name: f.read_bytes() for f in self.root.iterdir()}

        request = self.root / "request"
        request.write_text("private-token", encoding="utf-8")
        before = files()
        report = cli(self.root, "prompt-preview", *self.args, "--max-calls", "0")
        self.assertEqual(report["source_count"], 1)
        self.assertFalse(report["calls"]["can_start"])
        self.assertNotIn(str(self.root), json.dumps(report))
        policy = ("--evidence-from", "inventory", "1")
        for wrong in (("--evidence", self.source), policy, ("--context-file", self.source),
                      ("--plan-scale", "auto"), ("--planning-stage", "approval")):
            cli(self.root, "prompt-preview", "--module", "quant", "--request-file", request, *wrong, success=False)
        for args in (("--mission", self.mission, *policy), (*self.args, "--evidence-from", "quant", "3"),
                     (*self.args, "--evidence", self.source), (*self.args, "--context-file", self.root)):
            cli(self.root, "prompt-preview", *args, success=False)
        self.assertEqual(files(), before)

    def test_technique_only_preview_preserves_the_legacy_shape_and_cannot_guard_inputs(self):
        mission = json.loads(self.mission.read_text(encoding="utf-8"))
        flags = ("prompt-preview", "--mission", self.mission)
        old = cli(self.root, *flags)
        self.assertEqual(old, preview_planning_prompt(mission))
        self.assertTrue({"input_id", "parent_id", "source_count"}.isdisjoint(old))
        saved = self.root / "legacy.json"
        write_generation(saved, old)
        error = cli(self.root, "planning-brief", "--mission", self.mission, "--expect-preview", saved,
                    "--output", self.root / "unused.json", "--provider", "openai-compatible", success=False)
        self.assertIn("--bind-inputs", error)
        bound = cli(self.root, *flags, "--bind-inputs")
        self.assertEqual(bound, preview_planning_prompt(mission, bind_inputs=True))
        self.assertEqual(bound, dict(old, source_count=0, parent_id=None, input_id=bound["input_id"]))
        self.assertEqual(bound, cli(self.root, *flags, "--planning-stage", "approval"))
        with self.assertRaises(ValueError):
            preview_planning_prompt(mission, bind_inputs=1)
        cli(self.root, "prompt-preview", "--module", "collection", "--request-file", self.mission,
            "--bind-inputs", success=False)

    def test_changed_record_and_wrongly_typed_preview_stop_before_provider_setup(self):
        output, expected = self.root / "out.json", self.root / "preview.json"
        preview = cli(self.root, "prompt-preview", *self.args)
        parser = build_parser()
        args = parser.parse_args(["planning-brief", *map(str, self.args), "--expect-preview", str(expected),
                                  "--output", str(output)])
        with patch("palamedes_planning_brief.provider_from_config") as create:
            for wrong in (dict(preview, source_count=True), dict(preview, unrecognized=1), {}):
                expected.write_text(json.dumps(wrong), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "expected preview"):
                    args.func(args)
            expected.write_text(json.dumps(preview), encoding="utf-8")
            self.mission.write_text(json.dumps({"mission": "기획", "other": "changed"}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "expected preview"):
                args.func(args)
            create.assert_not_called()
        self.assertFalse(output.exists())
