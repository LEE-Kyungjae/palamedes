"""An explicit plan snapshot can seed review. Internal history stays in the workspace."""

from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from palamedes import build_parser, default_plan, plan_fingerprint
from palamedes_planning_brief import generate_planning_brief, preview_planning_prompt
from palamedes_sdk.local_files import write_new_json
from palamedes_sdk.modules import ObservationSet
from palamedes_sdk.plan_mission import planning_mission_from_plan
from palamedes_sdk.storage_reconciliation import VERSION, check_storage_snapshot, storage_snapshot
from test_expert_prompt import RecordingProvider
from test_observation_set import cite_all
from test_quant_handoff import cli, inventory
from test_storage_reconciliation import CUTOFF, PRIVATE, as_observation, assessment


FIELDS = dict(goal="  승인 조건과 의존성을 검토해  ", selected_option="제한 공개", success_metric="수집 누락 0건",
              planning_horizon="이번 분기", deadline="2026-12-31", review_cadence="매주",
              constraints=["원본 보존"], non_goals=["의존성"], definition_of_done=["원본 대조 완료"],
              phase_plan=["원본 대조", "누락 확인"])


def snapshot(**changes):
    plan = dict(default_plan(), **deepcopy(FIELDS), evidence=["private-token"], references=["private-token"],
                execution_tasks=["private-token"], notes="private-token", mission={"goal": "private-token"},
                mission_id="private-token", contract_fingerprint="private-token", execution_authority_issued=True)
    return dict(plan, **changes)


class PlanMissionTests(unittest.TestCase):
    def test_projected_fields_are_detached_and_preserve_constraints(self):
        plan = snapshot()
        original = deepcopy(plan)
        record = planning_mission_from_plan(plan)
        self.assertEqual(plan, original)
        self.assertEqual(record, dict(contract="palamedes-plan-mission/1", plan_fingerprint=plan_fingerprint(plan),
                                      mission=FIELDS))
        plan["constraints"].clear()
        record["mission"]["phase_plan"].clear()
        self.assertEqual(plan["phase_plan"], FIELDS["phase_plan"])
        self.assertEqual(record["mission"]["constraints"], FIELDS["constraints"])
        minimal = dict(default_plan(), goal="기획", non_goals="거래")
        self.assertEqual(planning_mission_from_plan(minimal)["mission"], {"goal": "기획", "non_goals": "거래"})

    def test_incomplete_versions_and_malformed_fields_do_not_silently_drop_constraints(self):
        for plan in (None, {}, {"goal": "기획"}, default_plan(), snapshot(goal="  "), snapshot(version="0.1"),
                     snapshot(schema_version="future"), snapshot(success_metric=False), snapshot(non_goals=None),
                     snapshot(non_goals=[{}]), snapshot(definition_of_done=[1]), snapshot(phase_plan=[" "]),
                     snapshot(constraints=[{"private-token": 1}]), snapshot(notes=float("nan"))):
            with self.subTest(plan=plan), self.assertRaises(ValueError):
                planning_mission_from_plan(plan)

    def test_private_edits_invalidate_resume_without_disclosing_the_edited_data(self):
        plan = snapshot()
        record = planning_mission_from_plan(plan)
        checkpoints = []
        options = dict(planning_stage="direction", expert_depth=2, max_calls=6)
        provider = RecordingProvider([{"text": "criteria"}, {"Decision Gate": "test"},
                                      {"text": "Use a Decision Gate"}, {"pass": True, "issues": []}])
        result = generate_planning_brief(record, provider, review_checkpoint=checkpoints.append, **options)
        self.assertEqual(len(checkpoints), 4)
        self.assertEqual(result["expert_prompt"]["techniques"][0]["term"], "Decision Gate")
        self.assertEqual([p["mission"] for p in provider.inputs[-2:]], [FIELDS, FIELDS])
        self.assertFalse(result["execution_authority_issued"])
        self.assertNotIn("private-token", json.dumps([result, checkpoints, provider.inputs]))
        self.assertNotIn(plan_fingerprint(plan), json.dumps(provider.inputs))
        replay = RecordingProvider([])
        resume = dict(options, resume_review=checkpoints[-1], provider=replay)
        changed = planning_mission_from_plan(dict(plan, notes="changed"))
        self.assertEqual(changed["mission"], record["mission"])
        with self.assertRaises(ValueError):
            preview_planning_prompt(changed, **resume)
        with self.assertRaises(ValueError):
            generate_planning_brief(changed, **resume)
        self.assertFalse(replay.inputs)
        same = planning_mission_from_plan(dict(plan, updated_at="later"))
        self.assertEqual(generate_planning_brief(same, **resume)["review_resume"]["reused_calls"], 4)
        self.assertEqual(replay.calls, 2)

    def test_ambiguous_or_missing_sources_do_not_initialize_a_workspace(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "plan.json"
            cli(root, "prompt-preview", "--plan-file", path, success=False)
            self.assertEqual(list(root.iterdir()), [])
            path.write_text('{"goal":"one","goal":"two"}', encoding="utf-8")
            cli(root, "prompt-preview", "--plan-file", path, success=False)
            for extra in (("--mission", path), ("--request-file", path), ("--module", "quant")):
                cli(root, "prompt-preview", "--plan-file", path, *extra, success=False)
            self.assertEqual(list(root.iterdir()), [path])

    def test_preview_generation_and_replay_bind_the_revision_and_both_sources(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            plan, other, sources, preview, output, receipt = (root / name for name in
                ("plan.json", "other", "sources", "preview", "output", "receipt"))
            current = snapshot()
            write_new_json(plan, current)
            write_new_json(other, dict(current, notes="private change"))
            original = plan.read_bytes()
            point = inventory().base
            quant = as_observation(point.evidence, parents=[point.collection_receipt])
            data = storage_snapshot(assessment(), **PRIVATE)
            storage = as_observation(check_storage_snapshot(data, cutoff=CUTOFF, share=True, record=lambda _: None))
            observations = ObservationSet((storage, quant))
            write_new_json(sources, observations.to_dict())
            inputs = ("--evidence", sources, "--evidence-from", "quant", point.evidence.receipt["version"],
                      "--evidence-from", "collection", VERSION, "--require-evidence-domain", "quant",
                      "--require-evidence-domain", "collection")
            flags = (*inputs, "--planning-stage", "direction")
            bare = cli(root, "prompt-preview", "--plan-file", plan)
            self.assertEqual(bare, preview_planning_prompt(planning_mission_from_plan(current), bind_inputs=True))
            self.assertEqual([t["term"] for t in bare["guidance"]["techniques"]], ["Decision Gate"])
            self.assertEqual(bare["source_count"], 0)
            expected = cli(root, "prompt-preview", "--plan-file", plan, *flags)
            self.assertEqual(expected["source_count"], 2)
            write_new_json(preview, expected)
            provider = RecordingProvider([])
            cite_all(provider.payloads[-1], observations.checked_observations())

            def generate(path):
                args = build_parser().parse_args(["planning-brief", "--plan-file", str(path), *map(str, flags),
                                                  "--expect-preview", str(preview), "--output", str(output)])
                with redirect_stdout(StringIO()) as stream:
                    args.func(args)
                return json.loads(stream.getvalue())

            with patch("palamedes_planning_brief.provider_from_config", return_value=provider) as create:
                with self.assertRaisesRegex(ValueError, "expected preview"):
                    generate(other)
                create.assert_not_called()
                self.assertFalse(output.exists())
                summary = generate(plan)
                with self.assertRaisesRegex(ValueError, "already exists"):
                    generate(plan)
                create.assert_called_once()
            self.assertEqual(summary["receipt"]["input_id"], expected["input_id"])
            self.assertNotIn("private-token", json.dumps([provider.inputs, summary, output.read_text(encoding="utf-8")]))
            write_new_json(receipt, summary)
            check = ("planning-verify", "--generation", output, "--receipt", receipt, *inputs)
            report = cli(root, *check, "--plan-file", plan)
            for key in ("mission_checked", "inputs_checked", "source_policy_checked", "evidence_checked"):
                self.assertTrue(report[key])
            self.assertFalse(report["execution_authority_issued"])
            self.assertIn("Mission record mismatch", cli(root, *check, "--plan-file", other, success=False))
            self.assertEqual(original, plan.read_bytes())
            self.assertFalse((root / ".palamedes").exists())
