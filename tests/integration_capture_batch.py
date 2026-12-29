"""Run with the same host dependencies and PYTHONPATH as integration_stored_capture.py."""

import json
import sys
import unittest
from dataclasses import replace
from functools import partial
from unittest.mock import Mock

from app.services.artifact_json_preview import field_selection
from capture_evidence_verifier import verify_capture_artifact_link
from investment_intelligence.adapters.dataground import DataGroundEvidenceAdapter

import integration_stored_capture
from palamedes_sdk.capture_batch import CaptureSubmission, capture_batch_to_quant
from palamedes_sdk.dataground_artifacts import StoredArtifactCheck


class CaptureBatchHostTests(unittest.TestCase):
    def test_host_batch_projection(self):
        host = integration_stored_capture.StoredArtifactHostTests()
        self.addCleanup(host.doCleanups)
        host.setUp()
        host.raw["revision"] = "first"
        if sys.platform.startswith("linux"):
            host.fields.append(dict(name="revision", selector="$.inventory.revision"))
            host.store("batch.json", "application/json", json.dumps([{}, {"inventory": host.raw}]).encode())
        else:
            # The DataGround parser may require Linux resource limits.
            host.fields = None
            host.store("batch.txt", "text/plain", b"inventory report: 100 tonnes")
        entry = CaptureSubmission("inventory:day1", host.capture, host.artifact, host.row)
        link = Mock(wraps=verify_capture_artifact_link)
        read = Mock(wraps=host.reader.verify)

        def convert(*args, **kwargs):
            host.calls.append("quant")
            return DataGroundEvidenceAdapter.from_capture(*args, **kwargs)

        check = StoredArtifactCheck(
            partial(read, budget=host.budget),
            partial(field_selection, host.fields) if host.fields else None,
        )
        options = dict(cutoff=host.cutoff, verify_link=link, from_capture=convert,
                       stored_artifact=check, record=host.records.append)
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            capture_batch_to_quant([entry, replace(entry, row=dict(host.row, value=101))], **options)
        link.assert_not_called()
        read.assert_not_called()

        batch = capture_batch_to_quant([entry, entry, entry], **options)
        (outcome, source), = batch.by_evidence.values()
        self.assertEqual(batch.evidence_ids, (outcome.output["evidence_id"],) * 3)
        self.assertEqual(host.records, [source, outcome.receipt])
        self.assertEqual(host.budget.bytes_read, host.path.stat().st_size)
        if host.fields:
            self.assertIn("registered_fields_at_stored_record_index", outcome.receipt["input_checks"])
        link.assert_called_once()
        read.assert_called_once()
        host.plan(outcome)

        original = host.path.read_bytes()
        host.path.write_bytes(original.replace(b"100", b"101"))
        self.assertEqual(host.path.stat().st_size, len(original))
        with self.assertRaisesRegex(ValueError, "Stored bytes"):
            capture_batch_to_quant([entry, entry], **options)
        self.assertEqual((link.call_count, read.call_count, host.calls), (2, 2, ["quant"]))
        self.assertEqual(host.records[-1]["status"], "rejected")


if __name__ == "__main__":
    unittest.main(verbosity=2)
