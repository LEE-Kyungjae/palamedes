"""Storage aggregates can inform a plan without masquerading as an individual file or row."""

from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, verify_planning_generation
from palamedes_sdk.evidence_modules import quant_module
from palamedes_sdk.expert_review import prepare_module_prompt, preview_module_prompt
from palamedes_sdk.modules import Observation, ObservationSet, SourcePolicy, run_module
from palamedes_sdk.review_summary import summarize_module_prompt
from palamedes_sdk.storage_reconciliation import (
    VERSION, check_storage_snapshot, storage_reconciliation_module, storage_snapshot,
)
from test_expert_prompt import RecordingProvider
from test_expert_review import StageProvider
from test_observation_set import cite_all
from test_quant_handoff import cli, inventory


CHECKED = "2026-01-03T09:00:00.000000001+09:00"
CUTOFF = "2026-01-03T00:00:00.000000001Z"
PRIVATE = dict(source_id="private-source", run_id="private-run", checked_at=CHECKED)
TERM = "Storage Reconciliation"


def assessment(**updates):
    base = dict(
        status="reconciling", observed_file_count=5, observed_unique_record_count=3,
        manifested_file_count=3, unmanifested_file_count=2, orphan_delivered_manifest_count=1,
        database_known_paper_count=4, database_papers_missing_file_count=1,
        duplicate_paper_id_count=1, duplicate_file_count=2, partial_file_count=1,
        corrupt_manifest_count=2, database_papers_missing_file_sample=["private-id"],
        corrupt_manifest_sample=["private-path"], storage_root="private-token",
    )
    return dict(base, **updates)


def as_observation(result, **options):
    return Observation.from_dict(result.export_observation(**options))


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = storage_snapshot(assessment(), **PRIVATE)
        self.records = []

    def check(self, snapshot, **kwargs):
        return check_storage_snapshot(snapshot, record=self.records.append, **{"cutoff": CUTOFF, **kwargs})

    def test_only_approved_counts_can_leave_the_host(self):
        self.assertNotIn("sample", str(self.snapshot))
        self.assertNotIn("private-token", str(self.snapshot))
        for invalid in (1, None, "yes", {}):
            with self.assertRaises(ValueError):
                storage_reconciliation_module(share=invalid)
        local = self.check(self.snapshot)
        with self.assertRaises(ValueError):
            local.export_observation()
        allowed = self.check(self.snapshot, share=True)
        self.assertEqual(local.output, allowed.output)
        self.assertNotEqual(local.receipt_id, allowed.receipt_id)
        self.assertEqual(allowed.receipt["terms"], [TERM])
        self.assertEqual(allowed.receipt["input_checks"], [
            "storage_reconciliation_counts", "storage_assessment_at_cutoff",
        ])
        packet = allowed.export_observation()
        self.assertNotIn("private-", json.dumps([packet, allowed.output, self.records]))
        summary = as_observation(allowed).checked_observation("collection")
        self.assertEqual(summary["evidence_id"], fingerprint(self.snapshot))
        self.assertIn(CHECKED, summary["statement"])
        for text in ("reconciling", "파일 5개", "미등록 2개", "고유 ID는 3개", "중복 ID 1개",
                     "추가 파일 2개", "파일 누락은 1건", "부분 파일은 1개", "손상으로 표시된 등록 내역은 2건"):
            self.assertIn(text, summary["statement"])
        for key in ("run_id", "source_id"):
            changed = self.check(dict(self.snapshot, **{key: "another"}))
            self.assertNotEqual(local.output["evidence_id"], changed.output["evidence_id"])

    def test_explicit_host_identity_and_availability(self):
        for key in PRIVATE:
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "identity"):
                storage_snapshot(assessment(**{key: "another"}), **PRIVATE)
        for change in (dict(run_id=" "), dict(source_id=" padded"), dict(checked_at="2026-01-03"),
                       dict(contract="future"), dict(sample=[]), dict(status="running"), dict(status="healthy")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.check(dict(self.snapshot, **change))
            self.assertEqual(self.records[-1]["phase"], "input")
        with self.assertRaisesRegex(ValueError, "unavailable"):
            self.check(self.snapshot, cutoff="2026-01-03T00:00:00Z")
        self.assertEqual(self.check(self.snapshot).output["checked_at"], CHECKED)
        self.assertNotIn("private-", str(self.records))

    def test_reject_contradictions_and_do_not_infer_missing_counts_from_samples(self):
        for name in self.snapshot["counts"]:
            incomplete = assessment()
            del incomplete[name]
            with self.subTest(missing=name), self.assertRaises(ValueError):
                storage_snapshot(incomplete, **PRIVATE)
            for value in (-1, None, False, 1.0, "1"):
                with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                    self.check(dict(self.snapshot, counts=dict(self.snapshot["counts"], **{name: value})))
        for change in (dict(observed_file_count=6), dict(duplicate_file_count=1), dict(duplicate_paper_id_count=0),
                       dict(duplicate_paper_id_count=3), dict(database_papers_missing_file_count=0),
                       dict(database_papers_missing_file_count=5), dict(unknown_count=1)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.check(dict(self.snapshot, counts=dict(self.snapshot["counts"], **change)))
        self.assertEqual(len(self.records), len(self.snapshot["counts"]) * 5 + 7)
        self.assertTrue(all(r["status"] == "rejected" and "output_id" not in r for r in self.records))

    def test_an_aggregate_never_grants_quant_row_access(self):
        parent = self.check(self.snapshot, share=True)
        convert = Mock()
        with self.assertRaisesRegex(ValueError, "upstream"):
            run_module(quant_module(convert), "backtest", {"row": {}, "cutoff": CUTOFF},
                       parent=parent, record=self.records.append)
        convert.assert_not_called()
        self.assertEqual((self.records[-1]["status"], self.records[-1]["phase"]), ("rejected", "input"))

    def test_review_is_separate_from_source_and_forbids_rewritten_totals(self):
        module = storage_reconciliation_module()
        for text in ("저장소 대조는 제외해", "Do not use storage reconciliation",
                     "저장소 대조와 백테스트의 승인 조건을 확인해"):
            self.assertFalse(preview_module_prompt(module, text, depth=2)["review_stages"])
        request = "미등록 파일과 DB 레코드의 저장소 대조 원인을 검토해"
        provider = StageProvider(repair=True)
        packet = prepare_module_prompt(module, request, provider, depth=2, diagnostic=True)
        inputs = dict(snapshot=self.snapshot, cutoff=CUTOFF)
        result = run_module(module, request, inputs, prepared_prompt=packet, record=self.records.append)
        self.assertEqual(result.output, self.check(self.snapshot).output)
        summary = summarize_module_prompt(module, request, packet, outcome=result)
        self.assertEqual(summary["selected_terms"], [TERM])
        self.assertNotIn("private-", str(provider.inputs))
        changed = dict(result.output, status="healthy")
        with self.assertRaisesRegex(ValueError, "summary"):
            run_module(replace(module, execute=lambda *_: changed), request, inputs, record=self.records.append)
        self.assertEqual(self.records[-1]["phase"], "verify")

    def test_aggregate_and_quant_claims_join_with_independent_policies(self):
        total = as_observation(self.check(self.snapshot, share=True))
        row = inventory().base
        measure = as_observation(row.evidence, parents=[row.collection_receipt])
        pair = ObservationSet((total, measure))
        only_quant = SourcePolicy((("quant", "2"),))
        both = SourcePolicy((("collection", VERSION), *only_quant.allowed))
        mission = {"mission": "저장소 대조와 백테스트의 승인 조건을 검토해"}
        provider = RecordingProvider([])
        cite_all(provider.payloads[-1], pair.checked_observations())
        records = []
        options = dict(planning_stage="direction", evidence=pair, supporting_domains=("collection", "quant"),
                       record=records.append)
        with self.assertRaisesRegex(ValueError, "upstream"):
            generate_planning_brief(mission, provider, source_policy=only_quant, **options)
        self.assertEqual(provider.calls, 0)
        result = generate_planning_brief(mission, provider, source_policy=both, **options)
        receipt = records[-1]
        self.assertIn(TERM, receipt["terms"])
        self.assertIn("Point-in-Time Analysis", receipt["terms"])
        self.assertEqual(provider.inputs[-1]["source_observations"], pair.checked_observations())
        self.assertNotIn("private-", str(provider.inputs))
        settings = dict(parents=pair.receipts(), mission_record=mission)
        report = verify_planning_generation(result, receipt, fingerprint(receipt), source_policy=both, **settings)
        self.assertTrue(report["source_policy_checked"])
        self.assertEqual(report["domains"], ["collection", "collection", "quant", "planning"])
        with self.assertRaisesRegex(ValueError, "upstream"):
            verify_planning_generation(result, receipt, fingerprint(receipt), source_policy=only_quant, **settings)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            for filename, data in (("storage", total.to_dict()), ("measure", measure.to_dict()), ("result", result),
                                   ("mission", mission), ("receipt", dict(receipt=receipt, parents=pair.receipts(),
                                                                          receipt_id=fingerprint(receipt)))):
                (folder / filename).write_text(json.dumps(data), encoding="utf-8")
            args = ["planning-verify", "--mission", "mission", "--generation", "result", "--receipt", "receipt",
                    "--evidence-from", "collection", VERSION, "--evidence-from", "quant", "2", "--review-summary"]
            checked = cli(folder, *args, "--evidence", "storage", "--evidence", "measure")
            self.assertEqual(checked["review_summary"]["selected_terms"], receipt["terms"])
            self.assertTrue(checked["evidence_checked"])
            failure = cli(folder, *args, "--evidence", "measure", "--evidence", "storage", success=False)
            self.assertIn("differs", failure)

    def test_cli_rechecks_the_original_and_refuses_stale_or_ambiguous_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            src, output = root / "snapshot", root / "evidence"
            src.write_text(json.dumps(self.snapshot), encoding="utf-8")
            args = ["storage-verify", "--input", src]
            command = [*args, "--cutoff", CUTOFF]
            default = cli(root, *command)
            self.assertEqual(set(root.iterdir()), {src})
            self.assertNotIn("statement", default)
            self.assertTrue(default["counts_checked"])
            self.assertFalse(default["evidence_checked"])
            self.assertEqual(default["status"], "reconciling")
            saved = cli(root, *command, "--export-evidence", output)
            packet = json.loads(output.read_text(encoding="utf-8"))
            self.assertNotIn("private-", str(packet))
            self.assertEqual(saved["receipt_id"], packet["receipt_id"])
            self.assertEqual(cli(root, *command, "--evidence", output), dict(saved, evidence_checked=True))
            self.assertIn("exists", cli(root, *command, "--export-evidence", output, success=False))
            self.assertIn("differs", cli(root, *args, "--cutoff", "2026-01-04T00:00:00Z",
                                         "--evidence", output, success=False))
            src.write_text(json.dumps(dict(self.snapshot, run_id="later-run")))
            self.assertIn("differs", cli(root, *command, "--evidence", output, success=False))
            src.write_text('{"run_id":"a","run_id":"b"}')
            self.assertIn("JSON", cli(root, *command, "--export-evidence", "blocked", success=False))
            self.assertEqual(set(root.iterdir()), {src, output})
            self.assertEqual(json.loads(output.read_text(encoding="utf-8")), packet)
