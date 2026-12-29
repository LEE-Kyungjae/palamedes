"""Retries are scoped to an explicit input batch and never survive a new host check."""

import json
import unittest
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import test_module_contract
import test_stored_capture
from palamedes_observe import fingerprint
from palamedes_sdk.capture_batch import CaptureSubmission, capture_batch_to_quant
from palamedes_sdk.dataground_artifacts import StoredArtifactCheck
from palamedes_sdk.evidence_modules import capture_to_quant
from palamedes_sdk.modules import Observation


class CaptureBatchTests(unittest.TestCase):
    def setUp(self):
        host = test_module_contract.CaptureTests()
        host.setUp()
        self.a = CaptureSubmission("record|sample", host.capture, host.artifact, dict(host.row, revision="v1"))
        self.b = replace(self.a, row=dict(self.a.row, revision="v2", value=101, claim="Corrected to 101 tonnes."))
        self.cutoff = host.cutoff
        self.records = []

        def convert(capture, row, **fields):
            evidence = host.from_capture(capture, row, **fields).to_dict()
            evidence["evidence_id"] = fingerprint(evidence)
            return SimpleNamespace(to_dict=lambda: evidence)

        self.verify = Mock(wraps=host.verify_link)
        self.convert = Mock(wraps=convert)
        self.options = dict(cutoff=self.cutoff, verify_link=self.verify, from_capture=self.convert,
                            record=self.records.append)

    def submit_batch(self, *items, **options):
        return capture_batch_to_quant(items, **{**self.options, **options})

    def test_repeated_inputs_share_one_result_and_preserve_first_seen_order(self):
        other = replace(self.a, record_id="sample", capture=dict(self.a.capture, source_id="inventory|record"))
        reordered = replace(self.a, row=dict(reversed(self.a.row.items())))
        batch = self.submit_batch(self.a, self.b, other, reordered, self.b)
        a, b, c = batch.by_evidence
        self.assertEqual(batch.evidence_ids, (a, b, c, a, b))
        self.assertEqual((self.verify.call_count, self.convert.call_count, len(self.records)), (3, 3, 6))
        self.assertEqual([v[0].output["value"] for v in batch.by_evidence.values()], [100, 101, 100])
        for key, (outcome, source) in batch.by_evidence.items():
            packet = outcome.export_observation(parents=[source])
            claim = Observation.from_dict(packet).checked_observation("quant")
            self.assertEqual(claim["evidence_id"], key)
            self.assertNotIn("record|sample", json.dumps(packet))
            self.assertNotIn(self.a.artifact["storage_uri"], json.dumps(packet))
        single = capture_to_quant(self.a.capture, self.a.artifact, self.a.row, **self.options)
        self.assertEqual(batch.by_evidence[a], (single, self.records[-2]))

    def test_missing_or_ambiguous_keys_stop_before_host_callbacks(self):
        missing = dict(self.a.row)
        del missing["revision"]
        for item in [None, {}, replace(self.a, row=missing), replace(self.a, capture=[]),
                     replace(self.a, artifact=None), replace(self.a, capture_record="x"),
                     replace(self.a, use=True), replace(self.a, record_id="other"),
                     replace(self.a, row=dict(self.a.row, value=float("nan"))),
                     replace(self.a, row={**self.a.row, 1: "numeric key"})]:
            with self.subTest(item=item), self.assertRaises(ValueError):
                self.submit_batch(self.a, item)
        for value in (None, "", " ", " padded", "padded ", 1, True, [], {}):
            for item in (replace(self.a, record_id=value), replace(self.a, row=dict(self.a.row, revision=value)),
                         replace(self.a, capture=dict(self.a.capture, source_id=value))):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    self.submit_batch(self.a, item)
        with self.assertRaises(ValueError):
            self.submit_batch()
        with self.assertRaises(TypeError):
            self.submit_batch(self.a, record=None)
        self.verify.assert_not_called()
        self.convert.assert_not_called()
        self.assertFalse(self.records)

    def test_changed_submission_is_never_a_retry_of_the_same_revision(self):
        for item in (
            replace(self.a, row=dict(self.a.row, value=101)),
            replace(self.a, row=dict(self.a.row, value=100.0)),
            replace(self.a, row=dict(self.a.row, quality_status="staging")),
            replace(self.a, artifact=dict(self.a.artifact, checksum="different")),
            replace(self.a, capture=dict(self.a.capture, captured_at="2026-03-01T00:00:00Z")),
            replace(self.a, capture_record={"raw": "private"}),
            replace(self.a, use={"purpose": "other"}),
        ):
            with self.subTest(item=item), self.assertRaisesRegex(ValueError, "same revision at index 2"):
                self.submit_batch(self.a, self.b, item)
        self.verify.assert_not_called()
        self.convert.assert_not_called()
        self.assertEqual(self.records, [])

    def test_generator_and_recorder_can_reuse_their_buffers(self):
        def stream():
            yield self.a
            self.a.row.update(self.b.row)
            yield self.a
            self.a.row.clear()

        batch = capture_batch_to_quant(stream(), **dict(self.options, record=lambda receipt: receipt.clear()))
        self.assertEqual(len(batch.by_evidence), 2)
        for (result, source), value in zip(batch.by_evidence.values(), (100, 101)):
            self.assertEqual(result.checked_output("quant")["value"], value)
            self.assertEqual(result.receipt["parent_id"], fingerprint(source))

    def test_failed_item_stops_the_batch_and_retains_earlier_receipts(self):
        bad = replace(self.b, row=dict(self.b.row, quality_status="staging"))
        third = replace(self.b, row=dict(self.b.row, revision="v3"))
        with self.assertRaisesRegex(ValueError, "curated"):
            self.submit_batch(self.a, self.a, bad, third)
        self.assertEqual([r["status"] for r in self.records], ["verified"] * 3 + ["rejected"])
        self.assertEqual((self.verify.call_count, self.convert.call_count), (2, 1))
        self.assertEqual(self.records[-1]["phase"], "input")
        with self.assertRaisesRegex(OSError, "offline"):
            self.submit_batch(self.a, self.b, record=Mock(side_effect=OSError("offline")))
        self.assertEqual((self.verify.call_count, self.convert.call_count), (3, 1))

    def test_adapter_must_issue_distinct_consistent_evidence_ids(self):
        with self.assertRaisesRegex(ValueError, "same evidence ID"):
            self.submit_batch(self.a, self.b, from_capture=test_module_contract.CaptureTests.from_capture)

        def malformed(capture, row, **fields):
            value = self.convert(capture, row, **fields).to_dict()
            return SimpleNamespace(to_dict=lambda: dict(value, evidence_id=" padded"))

        with self.assertRaisesRegex(ValueError, "recorded identifier"):
            self.submit_batch(self.a, from_capture=malformed, require_entitlement=self.fail)

    def test_replay_rechecks_license_and_cannot_export_a_private_result(self):
        use = dict(provider="station", dataset_id="inventory", as_of=self.cutoff, purpose="research")
        row = replace(self.a, capture=dict(self.a.capture, license_policy="entitlement:grant"), use=use)
        grant = Mock(return_value=dict(entitlement_id="grant", provider="station", dataset_id="inventory",
                                       registered_at=self.cutoff, effective_at=self.cutoff,
                                       permitted_purposes=["research"]))
        batch = self.submit_batch(row, row, require_entitlement=grant)
        grant.assert_called_once_with(entitlement_id="grant", **use)
        (result, source), = batch.by_evidence.values()
        with self.assertRaises(ValueError):
            result.export_observation(parents=[source])
        grant.return_value.update(expires_at=self.cutoff)
        with self.assertRaises(PermissionError):
            self.submit_batch(row, row, require_entitlement=grant)
        self.assertEqual(grant.call_count, 2)
        self.assertEqual(self.convert.call_count, 1)
        self.assertNotIn("grant", json.dumps(self.records))

    def test_delivered_json_must_cover_revision_and_is_checked_again_on_a_new_run(self):
        host = test_stored_capture.StoredCaptureTests()
        host.setUp()
        row = dict(host.row, revision="original")
        item = CaptureSubmission("record", host.capture, host.delivery, row)
        options = dict(cutoff=test_stored_capture.COMMITTED,
                       stored_artifact=StoredArtifactCheck(host.read, host.selector))
        with self.assertRaises(ValueError):
            self.submit_batch(item, item, **options)
        self.assertFalse(host.reads)
        self.convert.assert_not_called()

        def select(values):
            selection = host.selector(values)
            selection["fields"].append(dict(name="revision", path="$.revision",
                                             expected_sha256=fingerprint(values["revision"])))
            return selection

        host.result["json_field_evidence"]["fields"].append(
            dict(name="revision", path="$.revision", status="available", matches_staging_value=True))
        options["stored_artifact"] = StoredArtifactCheck(host.read, select)
        original = dict(row, _source_artifacts=[deepcopy(host.delivery)])
        promoted = replace(item, capture_record=original,
                           capture=dict(host.capture, record_index=1, content_hash=fingerprint(original)))
        batch = self.submit_batch(promoted, promoted, **options)
        (result, source), = batch.by_evidence.values()
        self.assertIn("captured_record_against_content_hash", source["input_checks"])
        self.assertIn("registered_fields_at_stored_record_index", result.receipt["input_checks"])
        self.assertEqual(len(host.reads), 1)
        host.result.update(sha256="b" * 64)
        with self.assertRaisesRegex(ValueError, "Stored bytes"):
            self.submit_batch(promoted, promoted, **options)
        self.assertEqual((len(host.reads), self.convert.call_count), (2, 1))
        with self.assertRaisesRegex(ValueError, "cutoff"):
            self.submit_batch(item, item, **dict(options, cutoff=self.cutoff))
        self.assertEqual((len(host.reads), self.convert.call_count), (2, 1))
