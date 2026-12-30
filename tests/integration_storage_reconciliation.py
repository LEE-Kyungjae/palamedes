"""Add DataGround's airflow/dags/utils to the integration_capture.py host paths."""

from pathlib import Path
import tempfile
import unittest

from storage_contract import assess_storage_reconciliation, build_storage_inventory

import integration_capture
from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, verify_planning_generation
from palamedes_sdk.modules import Observation, ObservationSet, SourcePolicy, verify_observations
from palamedes_sdk.storage_reconciliation import VERSION, check_storage_snapshot, storage_snapshot
from test_expert_prompt import RecordingProvider
from test_observation_set import cite_all


class StorageAssessmentHostTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = self.root = Path(temp.name)
        self.paths = [root / date / "private-001.pdf" for date in ("one", "two", "three")]
        for path in self.paths:
            path.parent.mkdir()
            path.write_bytes(b"synthetic sample")
        self.inventory = build_storage_inventory(self.paths, mount_path=root)
        self.manifests = list(self.inventory.paths_by_manifest_id)

    def check(self, assessment):
        snapshot = storage_snapshot(assessment, source_id="private-source", run_id="private-run",
                                    checked_at="2026-01-03T00:05:00Z")
        result = check_storage_snapshot(snapshot, cutoff="2026-01-03T00:05:00Z", share=True, record=lambda _: None)
        self.assertEqual(result.output["status"], assessment["status"])
        for key, value in result.output["counts"].items():
            self.assertEqual(assessment[key], value)
        self.assertNotIn("private-", str(result))
        return Observation.from_dict(result.export_observation())

    def test_finished_registration_can_still_report_anomalies(self):
        summary = assess_storage_reconciliation(self.inventory, delivered_manifest_ids=self.manifests,
                                                known_record_ids=["private-001"])
        self.assertEqual(summary["status"], "needs_review")
        self.assertIn("추가 파일 2개", self.check(summary).observation["statement"])
        single = build_storage_inventory(self.paths[:1], mount_path=self.root)
        healthy = assess_storage_reconciliation(single, delivered_manifest_ids=single.paths_by_manifest_id,
                                               known_record_ids=single.record_ids)
        self.assertEqual(healthy["status"], "healthy")
        self.check(healthy)

    def test_real_capture_and_storage_counts_have_separate_ancestry(self):
        mixed = assess_storage_reconciliation(
            self.inventory, delivered_manifest_ids=[self.manifests[0], "orphan"],
            known_record_ids=["private-001", "private-002"], partial_file_count=2,
            corrupt_manifest_ids=self.manifests[:1],
        )
        self.assertEqual(mixed["status"], "reconciling")
        report = self.check(mixed)
        host = integration_capture.HostAdapterTests()
        host.setUp()
        row = host.convert()
        measure = Observation.from_dict(row.export_observation(parents=host.records[:-1]))
        evidence = ObservationSet((report, measure))
        mission = {"mission": "저장소 대조와 백테스트의 승인 조건을 검토해"}
        policy = SourcePolicy((("collection", VERSION), ("quant", "2")))
        checked = verify_observations(
            ObservationSet.from_dict(evidence.to_dict()), source_policy=policy,
            expected_receipt_ids=(report.receipt_id, row.receipt_id), include_evidence_summary=True,
        )
        self.assertEqual((checked["source_count"], checked["ancestor_count"]), (2, 1))
        with self.assertRaisesRegex(ValueError, "receipt"):
            verify_observations(evidence, expected_receipt_ids=(row.receipt_id, report.receipt_id))
        provider = RecordingProvider([])
        cite_all(provider.payloads[-1], evidence.checked_observations())
        receipts = []
        plan = generate_planning_brief(mission, provider, evidence=evidence, source_policy=policy,
                                       supporting_domains=("collection", "quant"), planning_stage="direction",
                                       record=receipts.append)
        receipt, = receipts
        verified = verify_planning_generation(plan, receipt, fingerprint(receipt), mission_record=mission,
                                              parents=evidence.receipts(), source_policy=policy,
                                              expected_evidence=ObservationSet.from_dict(evidence.to_dict()),
                                              include_evidence_summary=True)
        self.assertTrue(verified["evidence_checked"])
        summary = verified["evidence_summary"]
        self.assertEqual(summary, dict(checked["evidence_summary"], supplied_evidence_checked=True))
        self.assertEqual(summary["ancestor_count"], 1)
        self.assertEqual(summary["direct_sources"], [
            dict(domain="collection", version=VERSION, required_checks=[],
                 input_checks=["storage_reconciliation_counts", "storage_assessment_at_cutoff"]),
            dict(domain="quant", version="2", input_checks=[], required_checks=[]),
        ])
        self.assertNotIn("private-", str(summary))
        self.assertNotIn(host.artifact["storage_uri"], str(summary))
        with self.assertRaisesRegex(ValueError, "evidence differs"):
            verify_planning_generation(plan, receipt, fingerprint(receipt), mission_record=mission,
                                       parents=evidence.receipts(), source_policy=policy,
                                       expected_evidence=ObservationSet((measure, report)))
        self.assertEqual(receipt["parent_ids"], [report.receipt_id, row.receipt_id])
        self.assertEqual(verified["domains"], ["collection", "collection", "quant", "planning"])
        self.assertTrue(verified["source_policy_checked"])
        self.assertNotIn("private-", str([provider.inputs, plan, receipts]))
        self.assertNotIn(host.artifact["storage_uri"], str(provider.inputs))
