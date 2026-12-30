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
from palamedes_observe import fingerprint
from palamedes_sdk.capture_batch import (
    CaptureSubmission, capture_batch_id, capture_batch_to_quant, summarize_capture_review,
)
from palamedes_sdk.dataground_artifacts import StoredArtifactCheck
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.expert_review import preview_module_prompt
from palamedes_sdk.review_usage import ReviewResponse, prepare_metered_review
from test_expert_review import StageProvider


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

        reviews = []
        for module, request in ((collection_module(link), "Source Capture"),
                                (quant_module(convert, stored_artifact=check), "Point-in-Time Analysis")):
            provider = StageProvider()
            preview = preview_module_prompt(module, request, depth=2)
            metered = prepare_metered_review(
                module, request, lambda stage, data: ReviewResponse(provider(stage, data), {"total_tokens": 3}),
                expected_preview=preview,
            )
            reviews.append((module, metered, fingerprint(metered.usage), provider))
            options[module.domain + "_review"] = metered.review
        batch = capture_batch_to_quant([entry, entry, entry], **options)
        batch_id = capture_batch_id(batch)
        for module, metered, usage_id, provider in reviews:
            summary = summarize_capture_review(module, metered, batch, expected_batch_id=batch_id,
                                               expected_usage_id=usage_id)
            self.assertEqual((summary["submissions"], summary["unique_results"]), (3, 1))
            self.assertEqual((summary["new"]["calls"], summary["new"]["total_tokens"]), (4, 12))
            self.assertEqual(summary["review_stages"], provider.calls)
            self.assertEqual(summary["outcome_checked"], module.domain == "quant")
            self.assertNotIn(usage_id, str(host.records))
            self.assertNotIn("private-marker", str(summary))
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
