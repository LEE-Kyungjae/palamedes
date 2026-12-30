"""Exercise a temporary DataGround mount and the investment adapter. No service calls.

Use Python 3.11+ with PyMongo and the investment dependencies. From the Palamedes checkout:
PYTHONPATH=.:../dataground/api:../dataground/api/app/services:../laplaces-demon/src \
    python tests/integration_stored_capture.py
"""

import hashlib
import json
import sys
import tempfile
import unittest
from copy import deepcopy
from functools import partial
from pathlib import Path
from unittest.mock import MagicMock

from app.services.artifact_json_preview import field_selection
from app.services.data_promotion_helpers import DataPromotionCaptureMixin, _stable_json
from app.services.stored_artifact_reader import ReadBudget, StoredArtifactReader
from capture_evidence_verifier import verify_capture_artifact_link
from investment_intelligence.adapters.dataground import DataGroundEvidenceAdapter
from provenance import apply_standard_provenance

from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, verify_planning_generation
from palamedes_sdk.dataground_artifacts import StoredArtifactCheck, bind_file_delivery
from palamedes_sdk.evidence_modules import capture_to_quant
from palamedes_sdk.modules import Observation, SourcePolicy
from test_expert_prompt import RecordingProvider
from test_planning_evidence import cite


ROW_POLICY = SourcePolicy((("quant", "3"),), required_checks=(("quant", "registered_fields_at_stored_record_index"),))


class StoredArtifactHostTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.reader = StoredArtifactReader()
        self.reader.mount = Path(folder.name)
        self.reader.base = self.reader.mount / "raw"
        self.reader.base.mkdir()
        self.reader.enabled = True
        self.raw = dict(symbol="COPPER", value=100, unit="tonne", claim="The sample was 100 tonnes.",
                        event_time="2026-01-01T00:00:00Z", known_at="2026-01-01T03:00:00Z")
        self.fields = [dict(name=k, selector="$.inventory." + k) for k in self.raw]
        self.cutoff = "2026-01-01T05:00:00Z"
        self.records, self.calls = [], []
        self.budget = ReadBudget()
        self.store("inventory.json", "application/json", json.dumps([
            dict(inventory=dict(self.raw, value=90)), dict(inventory=self.raw, internal="private-marker")
        ]).encode())

    def store(self, name, mime, data):
        self.path = self.reader.base / name
        self.path.write_bytes(data)
        checksum = hashlib.sha256(data).hexdigest()
        self.row = apply_standard_provenance(
            dict(self.raw, raw_uri=self.path.as_uri(), checksum=checksum, quality_status="curated",
                 transformation_lineage=["inventory-v1"], mime_type=mime),
            source_id="inventory", source_capture_id="c1", record_index=1, crawl_result_id="r1", run_id="run1",
        )
        reference, = self.row["_source_artifacts"]
        delivery = dict(storage_uri=self.path.as_uri(), checksum=checksum, source_capture_id="c1",
                        source_id="inventory", crawl_run_id="run1", file_name=name, size_bytes=len(data),
                        transfer_status="delivered", checksum_algorithm="sha256", metadata_committed_at=self.cutoff,
                        content_type=mime, connection_id="private-marker", source_local_path="private-marker")
        self.artifact = bind_file_delivery(reference, delivery)
        self.capture = dict(source_id="inventory", source_capture_id="c1", run_id="run1", crawl_result_id="r1",
                            captured_at="2026-01-01T04:00:00Z", content_hash=checksum,
                            artifact_manifest=[reference])

    def convert(self, **options):
        def convert_row(*args, **kwargs):
            self.calls.append("quant")
            return DataGroundEvidenceAdapter.from_capture(*args, **kwargs)
        check = StoredArtifactCheck(
            partial(self.reader.verify, budget=self.budget),
            partial(field_selection, self.fields) if self.fields else None,
        )
        return capture_to_quant(
            self.capture, self.artifact, self.row, cutoff=self.cutoff, record=self.records.append,
            verify_link=verify_capture_artifact_link, from_capture=convert_row, stored_artifact=check, **options,
        )

    def plan(self, outcome, *, source_policy=None):
        packet = outcome.export_observation(parents=self.records[:-1])
        parent = Observation.from_dict(json.loads(json.dumps(packet)))
        provider = RecordingProvider([])
        cite(provider.payloads[-1], packet["observation"])
        mission = {"mission": "Check the inventory hypothesis."}
        generation = generate_planning_brief(mission, provider, evidence=parent, record=self.records.append,
                                             planning_stage="direction", source_policy=source_policy)
        receipt = self.records[-1]
        report = verify_planning_generation(generation, receipt, fingerprint(receipt), parents=self.records[:-1],
                                            mission_record=mission, expected_evidence=outcome,
                                            source_policy=source_policy, include_evidence_summary=True)
        self.assertTrue(report["evidence_checked"])
        summary = report["evidence_summary"]
        self.assertEqual(summary["ancestor_count"], 1)
        self.assertTrue(summary["supplied_evidence_checked"])
        self.assertFalse(summary["producer_checks_repeated"])
        self.assertEqual(summary["direct_sources"], [{
            "domain": "quant", "version": "3", "input_checks": outcome.receipt["input_checks"],
            "required_checks": ["registered_fields_at_stored_record_index"] if source_policy else [],
        }])
        self.assertNotIn(self.raw["claim"], str(summary))
        if source_policy is not None:
            self.assertTrue(report["source_policy_checked"])
        self.assertEqual(report["domains"], ["collection", "quant", "planning"])
        self.assertEqual(self.calls, ["quant"])
        self.assertEqual(outcome.output["collected_at"], "2026-01-01T05:00:00Z")
        public = str([packet, self.records, generation, provider.inputs, summary])
        for excluded in ("private-marker", self.path.name, "storage_uri", "content_preview", "value_preview"):
            self.assertNotIn(excluded, public)
        self.assertIn(self.raw["claim"], public)

    def test_bytes_without_json_do_not_claim_field_verification(self):
        self.store("sample.txt", "text/plain", b"inventory report: private-marker")
        self.fields = None
        result = self.convert()
        self.assertEqual(result.receipt["input_checks"], ["stored_bytes_against_registered_metadata"])
        self.assertEqual(self.budget.bytes_read, self.path.stat().st_size)
        blocked = RecordingProvider([])
        with self.assertRaisesRegex(ValueError, "required input check"):
            generate_planning_brief({"mission": "Check the inventory hypothesis."}, blocked, evidence=result,
                                    source_policy=ROW_POLICY, planning_stage="direction")
        self.assertEqual(blocked.calls, 0)
        self.plan(result)

    def test_promotion_record_and_file_have_independent_digests(self):
        # Use the host's production record builder with a temporary database double.
        if not sys.platform.startswith("linux"):
            self.store("source.txt", "text/plain", b"inventory report: private-marker")
            self.fields = None
        host = DataPromotionCaptureMixin()
        host.db = MagicMock()
        host.db.crawl_results.find_one.return_value = {"run_id": "run1", "executed_at": self.capture["captured_at"]}
        record = deepcopy(self.row)
        capture = host._ensure_source_capture(source_capture_id="c1", source_id="inventory", crawl_result_id="r1",
                                               record_index=1, data=record)
        capture = host._link_source_capture_to_staging(
            source_capture=capture, source_capture_id="c1", staging_collection="staging",
            staging_id="row-1", staging_doc=self.row,
        )
        self.capture = json.loads(_stable_json(capture))
        self.assertEqual(self.capture["content_hash"], fingerprint(record))
        self.assertNotEqual(self.capture["content_hash"], self.artifact["checksum"])
        self.assertEqual(self.capture["artifact_manifest"][0]["checksum"], self.artifact["checksum"])
        with self.assertRaisesRegex(ValueError, "Conflicting artifact"):
            self.convert()
        with self.assertRaisesRegex(ValueError, "record hash"):
            self.convert(capture_record=dict(record, value=500))
        self.row.update(value=101)
        with self.assertRaisesRegex(ValueError, "Curated observation"):
            self.convert(capture_record=record)
        self.assertEqual((self.calls, self.budget.bytes_read), ([], 0))
        self.row.update(value=100)
        self.records.clear()
        result = self.convert(capture_record=record)
        self.assertEqual(self.records[0]["input_checks"], ["captured_record_against_content_hash"])
        if sys.platform.startswith("linux"):
            self.assertIn("registered_fields_at_stored_record_index", result.receipt["input_checks"])
        self.plan(result)

    def test_source_row_or_unavailable_parser(self):
        # The real reader can decline parsing if platform resource limits are unavailable.
        try:
            result = self.convert()
        except ValueError as exc:
            if sys.platform.startswith("linux") or "Stored JSON fields unavailable" not in str(exc):
                raise
            report = self.reader.verify(self.artifact, budget=ReadBudget(), max_chars=0,
                                        json_selection=field_selection(self.fields, self.row))
            self.assertEqual(report["json_field_evidence"]["reason"], "resource_limits_unavailable")
            self.assertEqual(self.calls, [])
            self.assertEqual(self.records[-1]["status"], "rejected")
            return
        self.assertEqual(result.receipt["input_checks"][-1], "registered_fields_at_stored_record_index")
        self.plan(result, source_policy=ROW_POLICY)

    def test_modified_or_missing_bytes_and_exhausted_budget(self):
        data = self.path.read_bytes()
        self.path.write_bytes(data.replace(b"100", b"999"))
        with self.assertRaisesRegex(ValueError, "Stored bytes"):
            self.convert()
        self.path.unlink()
        with self.assertRaisesRegex(ValueError, "Stored bytes"):
            self.convert()
        self.path.write_bytes(data)
        self.budget.deadline = 0
        with self.assertRaisesRegex(ValueError, "Stored bytes"):
            self.convert()
        self.assertEqual(self.calls, [])

    def test_mismatched_value_and_repointed_record(self):
        self.row["value"] = 90
        with self.assertRaisesRegex(ValueError, "Stored JSON"):
            self.convert()
        self.row["value"] = 100
        # A self-consistent reference to the other row must also fail on its contents.
        self.row["_record_index"] = self.row["_source_location"]["record_index"] = 0
        for item in [self.artifact, *self.row["_source_artifacts"]]:
            item["record_index"] = item["source_location"]["record_index"] = 0
        with self.assertRaisesRegex(ValueError, "Stored JSON"):
            self.convert()
        self.assertEqual(self.calls, [])

    def test_no_bytes_checked_before_availability_and_license(self):
        self.cutoff = "2026-01-01T04:59:59Z"
        with self.assertRaisesRegex(ValueError, "cutoff"):
            self.convert()
        self.cutoff = "2026-01-01T05:00:00Z"
        self.capture.update(license_policy="entitlement:local")
        with self.assertRaises(PermissionError):
            self.convert()
        self.assertEqual(self.budget.bytes_read, 0)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
