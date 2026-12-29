"""Check which direct producers a consumer needs, separately from the versions it accepts."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from palamedes import build_parser
from palamedes_observe import fingerprint
from palamedes_planning_brief import (
    generate_planning_brief, preview_planning_prompt, verify_planning_generation, write_generation,
)
from palamedes_sdk.modules import Module, ObservationSet, SourcePolicy, run_module
from palamedes_sdk.storage_reconciliation import VERSION, check_storage_snapshot, storage_snapshot
from test_expert_prompt import RecordingProvider
from test_observation_set import cite_all
from test_quant_handoff import cli, inventory
from test_source_policy import produce
from test_storage_reconciliation import CUTOFF, PRIVATE, as_observation, assessment


ALLOWED = (("collection", VERSION), ("quant", "2"), ("quant", "3"))
REQUIRED = ("collection", "quant")


class RequiredSourceTests(unittest.TestCase):
    def setUp(self):
        data = storage_snapshot(assessment(), **PRIVATE)
        self.storage = as_observation(check_storage_snapshot(data, cutoff=CUTOFF, share=True, record=lambda _: None))
        point = inventory().base
        self.quant = as_observation(point.evidence, parents=[point.collection_receipt])
        self.both = ObservationSet((self.storage, self.quant))
        self.mission = {"mission": "승인 조건을 검토해"}

    def test_optional_sources_and_version_alternatives(self):
        for invalid in (None, False, "quant", ["quant"], ("quant", "quant"), ("quant ",), ("",),
                        ("other",), (1,), (["collection"],)):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                SourcePolicy(ALLOWED, required_domains=invalid)
        versions = SourcePolicy(ALLOWED, required_domains=("quant",))
        for version in ("2", "3"):
            versions.require(({"domain": "quant", "version": version},))
        with self.assertRaisesRegex(ValueError, "version"):
            versions.require(({"domain": "quant", "version": "4"},))
        for item in (self.storage, self.quant):
            preview = preview_planning_prompt(self.mission, evidence=item, source_policy=SourcePolicy(ALLOWED))
            self.assertEqual(preview["source_policy_id"], fingerprint(sorted(ALLOWED)))
            self.assertEqual(preview["source_count"], 1)

    def test_shared_domain_and_its_ancestors_cannot_replace_missing_producer(self):
        self.assertEqual(self.quant.parents[0]["domain"], "collection")
        duplicate_domain = ObservationSet((self.quant, produce("quant", "3", "second")))
        check, record, execute = Mock(), Mock(), Mock()
        policy = SourcePolicy(ALLOWED, required_domains=REQUIRED)
        consumer = Module("analyst", "1", (), execute, Mock(), check_input=check, source_policy=policy,
                          consumes_observation_set=True)
        with self.assertRaisesRegex(ValueError, "required.*collection"):
            run_module(consumer, "test", {}, parent=duplicate_domain, record=record)
        check.assert_not_called()
        execute.assert_not_called()
        self.assertEqual(record.call_args.args[0]["phase"], "input")
        for item, missing in ((self.quant, "collection"), (duplicate_domain, "collection"), (self.storage, "quant")):
            with self.subTest(missing=missing), self.assertRaisesRegex(ValueError, "required.*" + missing):
                preview_planning_prompt(self.mission, evidence=item, source_policy=policy)

    def test_preview_binds_required_set_independently_of_source_order(self):
        def preview(required, allowed=ALLOWED):
            policy = SourcePolicy(allowed, required_domains=required)
            return preview_planning_prompt(self.mission, evidence=self.both, source_policy=policy)
        strict = preview(REQUIRED)
        self.assertEqual(strict, preview(REQUIRED[::-1], ALLOWED[::-1]))
        for other in (preview(()), preview(("quant",)), preview(("collection",)), preview(REQUIRED, ALLOWED[:2])):
            self.assertNotEqual(strict["source_policy_id"], other["source_policy_id"])
            self.assertEqual(strict["input_id"], other["input_id"])
        self.assertNotIn(VERSION, json.dumps(strict))

    def test_resume_and_offline_replay_check_the_current_hosts_requirements(self):
        steps = [{"text": "Set criteria"}, {"Decision Gate": "Specify the criteria"},
                 {"text": "Use a Decision Gate"}, {"pass": True, "issues": []}]
        policy = SourcePolicy(ALLOWED, required_domains=REQUIRED)
        provider = RecordingProvider(steps)
        receipts, checkpoints = [], []
        cite_all(provider.payloads[-1], self.both.checked_observations())
        options = dict(planning_stage="direction", expert_depth=2, max_calls=6, record=receipts.append,
                       source_policy=policy, review_checkpoint=checkpoints.append)
        result = generate_planning_brief(self.mission, provider, evidence=self.both, **options)
        receipt, = receipts
        self.assertNotIn(VERSION, json.dumps(provider.inputs))
        resumed = RecordingProvider([])
        with self.assertRaisesRegex(ValueError, "required.*collection"):
            generate_planning_brief(self.mission, resumed, evidence=self.quant, resume_review=checkpoints[-1],
                                    **options)
        self.assertEqual((resumed.calls, receipts[-1]["phase"]), (0, "input"))

        def replay(current):
            return verify_planning_generation(result, receipt, fingerprint(receipt), parents=self.both.receipts(),
                                              mission_record=self.mission, source_policy=current)
        self.assertTrue(replay(policy)["source_policy_checked"])
        missing = SourcePolicy((*ALLOWED, ("warehouse", "1")), required_domains=("warehouse",))
        with self.assertRaisesRegex(ValueError, "required.*warehouse"):
            replay(missing)

    def test_cli_rejects_missing_evidence_and_relaxed_preview_before_provider_setup(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            mission, row, counts = (root / name for name in ("mission", "row", "counts"))
            write_generation(mission, self.mission)
            write_generation(row, self.quant.to_dict())
            write_generation(counts, self.storage.to_dict())
            allowed = ("--evidence-from", "collection", VERSION, "--evidence-from", "quant", "2")
            needed = ("--require-evidence-domain", "collection", "--require-evidence-domain", "quant")
            inputs = ("--mission", mission, "--evidence", row, *allowed)
            both = (*inputs, "--evidence", counts)
            preview = cli(root, "prompt-preview", *both, *needed)
            expected, output = root / "expected", root / "unused"
            write_generation(expected, preview)
            self.assertEqual(preview["source_count"], 2)
            for invalid in (("--mission", mission, "--evidence", row, *needed),
                            (*both, *needed, "--require-evidence-domain", "quant"),
                            ("--module", "quant", "--request-file", mission, *needed)):
                cli(root, "prompt-preview", *invalid, success=False)
            parser = build_parser()
            with patch("palamedes_planning_brief.provider_from_config") as create:
                for flags, message in (((*inputs, *needed), "required.*collection"),
                                       ((*both, "--expect-preview", expected), "expected preview")):
                    args = parser.parse_args(["planning-brief", *map(str, flags), "--output", str(output)])
                    with self.assertRaisesRegex(ValueError, message):
                        args.func(args)
                create.assert_not_called()
            self.assertFalse(output.exists())

    def test_cli_rechecks_a_previous_plan_with_only_a_quant_row(self):
        provider = RecordingProvider([])
        cite_all(provider.payloads[-1], [self.quant.checked_observation()])
        records = []
        result = generate_planning_brief(self.mission, provider, planning_stage="direction",
                                         evidence=self.quant, record=records.append)
        receipt, = records
        with TemporaryDirectory() as directory:
            root = Path(directory)
            write_generation(root / "result", result)
            write_generation(root / "record", dict(receipt=receipt, receipt_id=fingerprint(receipt),
                                                   parents=list(self.quant.parents) + [self.quant.receipt]))
            flags = ("planning-verify", "--generation", "result", "--receipt", "record", "--review-summary",
                     "--evidence-from", "collection", VERSION, "--evidence-from", "quant", "2")
            self.assertTrue(cli(root, *flags, "--require-evidence-domain", "quant")["source_policy_checked"])
            error = cli(root, *flags, "--require-evidence-domain", "collection", success=False)
            self.assertIn("collection", error)
