"""Use the temporary DataGround mount and real adapter from integration_stored_capture."""

import json
import sys
import unittest
from copy import deepcopy
from functools import partial
from unittest.mock import Mock

from app.services.artifact_json_preview import field_selection
from app.services.stored_artifact_reader import MAX_BYTES, ReadBudget
from capture_evidence_verifier import verify_capture_artifact_link
from investment_intelligence.adapters.dataground import DataGroundEvidenceAdapter

import integration_stored_capture
from palamedes_sdk import dataground_artifacts as artifacts
from palamedes_sdk.capture_batch import CaptureSubmission, capture_batch_to_quant


class ArtifactFailureHostTests(unittest.TestCase):
    def setUp(self):
        self.host = integration_stored_capture.StoredArtifactHostTests()
        self.addCleanup(self.host.doCleanups)
        self.host.setUp()

    def denied(self, kind, reason):
        with self.assertRaises(kind) as failed:
            self.host.convert()
        self.assertEqual(failed.exception.reason, reason)
        self.assertEqual(self.host.calls, [])
        self.assertEqual(self.host.records[-1]["error_type"], kind.__name__)
        self.assertNotIn(str(self.host.reader.mount), str(failed.exception))
        self.assertNotIn("private-marker", str(self.host.records))

    def test_storage_access_and_budgets_are_distinct(self):
        host = self.host
        host.reader.enabled = False
        self.denied(artifacts.StorageUnavailable, "storage_unavailable_or_not_allowed")
        host.reader.enabled = True
        host.budget.deadline = 0
        self.denied(artifacts.StoredReadLimitExceeded, "time_limit_exceeded")
        host.budget = ReadBudget()
        host.budget.bytes_read = MAX_BYTES
        self.denied(artifacts.StoredReadLimitExceeded, "size_limit_exceeded")

    def test_deadline_after_digest_prevents_partial_acceptance(self):
        host = self.host
        # A small read, EOF, then the remaining time check for the JSON reader.
        host.budget.remaining_seconds = Mock(side_effect=[2, 2, TimeoutError("private-marker")])
        self.denied(artifacts.StoredReadLimitExceeded, "time_limit_exceeded")
        self.assertEqual(host.budget.bytes_read, host.path.stat().st_size)
        self.assertNotIn("input_checks", host.records[-1])

    def test_registered_fields_mismatch_or_resource_limit(self):
        host = self.host
        report = host.reader.verify(host.artifact, max_chars=0, budget=ReadBudget(),
                                    json_selection=field_selection(host.fields, host.row))
        self.assertTrue(report["verified"])
        if report["json_field_evidence"].get("reason") == "resource_limits_unavailable":
            self.assertFalse(sys.platform.startswith("linux"))
            self.denied(artifacts.StoredJSONUnavailable, "resource_limits_unavailable")
            return
        self.assertEqual(report["json_field_evidence"]["status"], "available")
        host.row["value"] = 90
        self.denied(artifacts.StoredJSONMismatch, "json_value_mismatch")
        host.row["value"] = 100
        host.fields[0]["selector"] = "$.inventory.absent"
        self.denied(artifacts.StoredJSONMismatch, "json_field_missing")
        host.store("invalid.json", "application/json", b'{"inventory":')
        self.denied(artifacts.StoredJSONUnavailable, "json_preview_resource_limit_or_parse_error")

    def test_repair_and_resubmit_a_batch_before_planning(self):
        host = self.host
        host.raw["revision"] = "original"
        if sys.platform.startswith("linux"):
            host.fields.append(dict(name="revision", selector="$.inventory.revision"))
            host.store("sample.json", "application/json", json.dumps([{}, {"inventory": host.raw}]).encode())
        else:
            host.fields = None
            host.store("sample.txt", "text/plain", b"inventory report: 100 tonnes")
        original = host.path.read_bytes()
        item = CaptureSubmission("sample", host.capture, host.artifact, host.row)
        read = Mock(wraps=host.reader.verify)
        check = artifacts.StoredArtifactCheck(partial(read, budget=host.budget),
                                              partial(field_selection, host.fields) if host.fields else None)

        def convert(*args, **kwargs):
            host.calls.append("quant")
            return DataGroundEvidenceAdapter.from_capture(*args, **kwargs)

        def submit():
            return capture_batch_to_quant([item, item], cutoff=host.cutoff, record=host.records.append,
                                          verify_link=verify_capture_artifact_link, from_capture=convert,
                                          stored_artifact=check)

        host.path.unlink()
        with self.assertRaises(artifacts.StoredFileMissing):
            submit()
        host.path.write_bytes(original.replace(b"100", b"101"))
        with self.assertRaises(artifacts.StoredBytesMismatch):
            submit()
        self.assertEqual(host.calls, [])
        failed = host.records
        self.assertEqual([r["error_type"] for r in failed if r["status"] == "rejected"],
                         ["StoredFileMissing", "StoredBytesMismatch"])
        snapshot = deepcopy(failed)
        host.records = []
        host.path.write_bytes(original)
        batch = submit()
        (outcome, source), = batch.by_evidence.values()
        self.assertEqual(read.call_count, 3)
        self.assertEqual(host.records, [source, outcome.receipt])
        self.assertEqual(batch.evidence_ids, (outcome.output["evidence_id"],) * 2)
        host.plan(outcome)
        self.assertEqual(failed, snapshot)


if __name__ == "__main__":
    unittest.main(verbosity=2)
