"""A version label alone cannot tell a checked JSON row from a file-only capture."""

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
from palamedes_sdk.modules import InputChecks, Module, Observation, ObservationSet, SourcePolicy, run_module
from test_expert_prompt import RecordingProvider
from test_planning_evidence import cite
from test_quant_handoff import cli
import test_stored_capture


ROW = "registered_fields_at_stored_record_index"
FILE = "stored_bytes_against_registered_metadata"
ALLOWED = (("quant", "3"), ("collection", "1"))
MISSION = {"mission": "승인 조건을 검토해"}


def stored_observation(*, row):
    case = test_stored_capture.StoredCaptureTests()
    case.setUp()
    if not row:
        case.delivery.update(file_name="sample.pdf", content_type="application/pdf")
        case.result.update(is_pdf=True, pdf_header_valid=True)
        case.result.pop("json_field_evidence")
        case.selector = None
    outcome = case.convert()
    return Observation.from_dict(outcome.export_observation(parents=case.receipts[:-1]))


def verified_point(name, checks, *, domain="quant", parent=None):
    module = Module(domain, "3" if domain == "quant" else "1", (),
                    lambda *_: {"key": name, "text": name}, lambda *_: (name,),
                    check_input=lambda _: InputChecks(checks) if checks else None,
                    observation_fields=("key", "text"))
    return run_module(module, "test", {}, parent=parent, record=lambda _: None)


class EvidenceCheckTests(unittest.TestCase):
    def test_check_names_must_be_unique_and_scoped(self):
        for checks in (None, False, [], ("quant", ROW), (("quant",),), (["quant", ROW],),
                       (("other", ROW),), (("quant", " "),), (("quant", "row.1 "),),
                       (("quant", ["row"]),), (("quant", "Upper"),), (("quant", ROW),) * 2):
            with self.subTest(checks=checks), self.assertRaises(ValueError):
                SourcePolicy(ALLOWED, required_checks=checks)

    def test_policy_id_binds_checks_and_preserves_old_ids(self):
        self.assertEqual(SourcePolicy(ALLOWED).policy_id, fingerprint(sorted(ALLOWED)))
        prior = SourcePolicy(ALLOWED, required_domains=("quant",))
        self.assertEqual(prior.policy_id, fingerprint({"allowed": sorted(ALLOWED), "required_domains": ["quant"]}))
        checks = (("quant", FILE), ("quant", ROW))
        policy = SourcePolicy(ALLOWED, required_checks=checks)
        self.assertEqual(policy.policy_id, SourcePolicy(ALLOWED[::-1], ("quant",), checks[::-1]).policy_id)
        self.assertNotEqual(prior.policy_id, policy.policy_id)
        self.assertNotEqual(policy.policy_id, SourcePolicy(ALLOWED, required_checks=checks[:1]).policy_id)
        self.assertNotEqual(policy.policy_id, SourcePolicy(ALLOWED, ("collection",), checks).policy_id)
        with self.assertRaisesRegex(ValueError, "version"):
            policy.require(({"domain": "quant", "version": "2", "input_checks": [FILE, ROW]},))

    def test_all_checks_must_appear_on_each_row(self):
        policy = SourcePolicy(ALLOWED, required_checks=(("quant", FILE), ("quant", ROW)))
        good = stored_observation(row=True)
        file_only = stored_observation(row=False)
        self.assertEqual(good.checked_observation(), file_only.checked_observation())
        loose = SourcePolicy(ALLOWED)
        loose.require((file_only.receipt,))
        policy.require((good.receipt,))
        for invalid in (None, ROW, {FILE: True, ROW: True}, [ROW], [FILE], [FILE, ROW, ROW]):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "check"):
                policy.require((good.receipt, dict(good.receipt, input_checks=invalid)))

        execute, preflight = Mock(), Mock()
        consumer = Module("sink", "1", (), execute, lambda *_: ("id",), source_policy=policy,
                          consumes_observation_set=True, check_input=preflight)
        parent = verified_point("parent", (ROW,), domain="collection")
        child = verified_point("child", (FILE,), parent=parent)
        partial = Observation.from_dict(child.export_observation(parents=[parent.receipt]))
        other = Observation.from_dict(parent.export_observation())
        for items in ((partial, good), (good, partial), (partial, other)):
            rejected = []
            with self.assertRaisesRegex(ValueError, "check"):
                run_module(consumer, "test", {}, parent=ObservationSet(items), record=rejected.append)
            self.assertEqual(rejected[0]["phase"], "input")
        execute.assert_not_called()
        preflight.assert_not_called()
        with self.assertRaisesRegex(ValueError, "required.*quant"):
            preview_planning_prompt(MISSION, evidence=other, source_policy=policy)
        strict = SourcePolicy(ALLOWED, ("collection",), (("quant", ROW),))
        preview_planning_prompt(MISSION, evidence=ObservationSet((other, good)), source_policy=strict)
        with self.assertRaisesRegex(ValueError, "required.*collection"):
            preview_planning_prompt(MISSION, evidence=good, source_policy=strict)

    def test_planning_rejects_file_only_before_resume(self):
        policy = SourcePolicy(ALLOWED, required_checks=(("quant", ROW),))
        good = stored_observation(row=True)
        bad = stored_observation(row=False)
        receipts, saved = [], []
        options = dict(planning_stage="direction", expert_depth=2, max_calls=6, source_policy=policy)
        preview = preview_planning_prompt(MISSION, evidence=good, **options)
        provider = RecordingProvider([{"text": "criteria"}, {"Decision Gate": "criteria"},
                                      {"text": "Apply the Decision Gate"}, {"pass": True, "issues": []}])
        cite(provider.payloads[-1], good.checked_observation())
        result = generate_planning_brief(MISSION, provider, evidence=good, record=receipts.append,
                                         review_checkpoint=saved.append, expected_preview=preview, **options)
        self.assertEqual((provider.calls, len(saved)), (6, 4))
        self.assertNotIn(ROW, json.dumps([preview, provider.inputs, receipts, result]))
        receipt, = receipts
        report = verify_planning_generation(result, receipt, fingerprint(receipt), mission_record=MISSION,
                                            parents=[*good.parents, good.receipt], source_policy=policy,
                                            context="", expected_preview=preview)
        self.assertTrue(report["source_policy_checked"] and report["preview_checked"])
        stopped = RecordingProvider([])
        with self.assertRaisesRegex(ValueError, "check"):
            generate_planning_brief(MISSION, stopped, evidence=bad, record=receipts.append,
                                    review_checkpoint=saved.append, resume_review=saved[-1], **options)
        self.assertEqual((receipts[-1]["phase"], stopped.calls, len(saved)), ("input", 0, 4))
        cite(stopped.payloads[-1], good.checked_observation())
        resumed = generate_planning_brief(MISSION, stopped, evidence=good, resume_review=saved[-1], **options)
        self.assertEqual((resumed["review_resume"]["reused_calls"], stopped.calls), (4, 2))

    def test_wrong_scope_stops_before_provider_creation(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for name, value in (("mission", MISSION), ("good", stored_observation(row=True).to_dict()),
                                ("bad", stored_observation(row=False).to_dict()), ("checkpoint", {})):
                write_generation(root / name, value)
            allowed = ("--mission", root / "mission", "--evidence-from", "quant", "3")
            needed = ("--require-evidence-check", "quant", ROW)
            good = (*allowed, "--evidence", root / "good")
            bad = (*allowed, "--evidence", root / "bad")
            expected = cli(root, "prompt-preview", *good, *needed)
            write_generation(root / "expected", expected)
            for invalid in (("--mission", root / "mission", "--evidence", root / "good"),
                            (*good, *needed), ("--module", "quant", "--request-file", root / "mission")):
                cli(root, "prompt-preview", *invalid, *needed, success=False)
            parser = build_parser()
            run = ("planning-brief", "--output", root / "unused")
            with patch("palamedes_planning_brief.provider_from_config") as create:
                for flags, error in (((*run, *bad, *needed), "check"),
                                     (("prompt-preview", *bad, *needed, "--resume-review", root / "checkpoint"), "check"),
                                     ((*run, *good, "--expect-preview", root / "expected"), "expected preview")):
                    args = parser.parse_args(list(map(str, flags)))
                    with self.assertRaisesRegex(ValueError, error):
                        args.func(args)
                create.assert_not_called()
            self.assertFalse((root / "unused").exists())

    def test_cli_preview_and_replay(self):
        for row in (True, False):
            point = stored_observation(row=row)
            provider = RecordingProvider([])
            cite(provider.payloads[-1], point.checked_observation())
            records = []
            result = generate_planning_brief(MISSION, provider, planning_stage="direction",
                                             evidence=point, record=records.append)
            receipt, = records
            with TemporaryDirectory() as folder:
                root = Path(folder)
                write_generation(root / "result", result)
                write_generation(root / "record", dict(receipt=receipt, receipt_id=fingerprint(receipt),
                                                       parents=[*point.parents, point.receipt]))
                flags = ("planning-verify", "--generation", "result", "--receipt", "record",
                         "--evidence-from", "quant", "3", "--require-evidence-check", "quant", FILE)
                self.assertTrue(cli(root, *flags)["source_policy_checked"])
                replay = cli(root, *flags, "--require-evidence-check", "quant", ROW, success=row)
                if row:
                    self.assertTrue(replay["source_policy_checked"])
                else:
                    self.assertIn("check", replay)
