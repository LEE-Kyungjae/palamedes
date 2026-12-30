"""Only known reader outcomes may cross the DataGround/Quant boundary."""

from copy import deepcopy
import json
import unittest

from palamedes_sdk import dataground_artifacts as artifacts
import test_capture_reference
import test_stored_capture


class ArtifactFailureTests(unittest.TestCase):
    def setUp(self):
        self.host = test_stored_capture.StoredCaptureTests()
        self.host.setUp()
        self.good = deepcopy(self.host.result)

    def refused(self, report, kind, reason):
        self.host.result = report
        before = deepcopy(report)
        count = len(self.host.reads)
        with self.assertRaises(kind) as failed:
            self.host.convert()
        exc = failed.exception
        self.assertIsInstance(exc, ValueError)
        self.assertIsInstance(exc, artifacts.StoredArtifactError)
        self.assertEqual(exc.reason, reason)
        self.assertEqual(report, before)
        self.assertEqual(len(self.host.reads), count + 1)
        self.assertEqual(self.host.conversions, [])
        receipt = self.host.receipts[-1]
        self.assertEqual((receipt["domain"], receipt["phase"], receipt["status"], receipt["error_type"]),
                         ("quant", "input", "rejected", kind.__name__))
        self.assertNotIn("input_checks", receipt)
        self.assertNotIn("output_id", receipt)
        details = json.dumps([str(exc), repr(exc), vars(exc), receipt], ensure_ascii=False)
        for private in ("DO NOT COPY", self.host.delivery["storage_uri"], self.host.row["claim"], "private/path"):
            self.assertNotIn(private, details)
        self.assertNotIn(reason, json.dumps(receipt))

    def test_recognized_byte_failures_retain_the_reported_limit_or_mismatch(self):
        for status, kind in (
            ("missing", artifacts.StoredFileMissing),
            ("storage_unavailable_or_not_allowed", artifacts.StorageUnavailable),
            ("size_limit_exceeded", artifacts.StoredReadLimitExceeded),
            ("time_limit_exceeded", artifacts.StoredReadLimitExceeded),
            ("changed_during_read", artifacts.StoredBytesMismatch),
            ("mismatch", artifacts.StoredBytesMismatch),
            ("metadata_incomplete", artifacts.InvalidStoredReport),
        ):
            with self.subTest(status=status):
                self.refused(dict(verified=False, scope=self.good["scope"], status=status,
                                  error="DO NOT COPY"), kind, status)
        late = dict(self.good, status="time_limit_exceeded")
        del late["json_field_evidence"]
        self.refused(late, artifacts.StoredReadLimitExceeded, "time_limit_exceeded")

    def test_invalid_byte_report_does_not_claim_a_known_failure_or_disclose_content(self):
        base = dict(verified=False, scope=self.good["scope"], status="missing")
        for bad in (None, [], {}, dict(base, verified=0), dict(base, verified=True), dict(base, scope="other"),
                    dict(base, status="private/path"), dict(base, status=["private/path"]),
                    dict(self.good, storage_uri="private/path"), dict(self.good, size_bytes=True)):
            self.refused(bad, artifacts.InvalidStoredReport, "invalid_bytes_report")

    def test_json_reader_refusals_do_not_count_as_verified_bytes_alone(self):
        for reason, kind in (
            ("json_preview_size_limit", artifacts.StoredReadLimitExceeded),
            ("json_bytes_changed_after_verification", artifacts.StoredBytesMismatch),
            ("json_record_index_not_available", artifacts.StoredJSONUnavailable),
            ("resource_limits_unavailable", artifacts.StoredJSONUnavailable),
            ("json_preview_resource_limit_or_parse_error", artifacts.StoredJSONUnavailable),
        ):
            with self.subTest(reason=reason):
                evidence = dict(status="unavailable", reason=reason, diagnostic="private/path")
                self.refused(dict(self.good, json_field_evidence=evidence), kind, reason)

    def test_partial_or_unrecognized_field_reports_have_no_specific_diagnosis(self):
        complete = self.good["json_field_evidence"]
        fields = complete["fields"]
        unavailable = dict(status="unavailable", reason="resource_limits_unavailable")
        for evidence in (
            None, {}, dict(unavailable, fields=fields), dict(unavailable, reason="private/path"),
            dict(unavailable, reason={"error": "private/path"}), dict(complete, record_index=True),
            dict(complete, fields=fields[:-1]), dict(complete, fields=fields[::-1]),
            dict(complete, fields=[dict(fields[0], status="missing"), *fields[1:]]),
            dict(complete, fields=[dict(fields[0], matches_staging_value=0), *fields[1:]]),
            dict(complete, fields=[dict(fields[0], matches_staging_value=False), *fields[1:-1], None]),
        ):
            self.refused(dict(self.good, json_field_evidence=evidence), artifacts.InvalidStoredReport,
                         "invalid_json_report")

    def test_missing_or_changed_field_requires_the_correct_field_identity(self):
        for reason in ("json_field_missing", "json_value_mismatch"):
            report = deepcopy(self.good)
            field = report["json_field_evidence"]["fields"][-1]
            if reason == "json_field_missing":
                field["status"] = "missing"
                del field["matches_staging_value"]
            else:
                field["matches_staging_value"] = False
            self.refused(report, artifacts.StoredJSONMismatch, reason)
            field["path"] = "private/path"
            self.refused(report, artifacts.InvalidStoredReport, "invalid_json_report")

    def test_reopening_a_reference_requires_a_fresh_successful_read(self):
        consumer = test_capture_reference.CaptureReferenceTests()
        consumer.setUp()
        consumer.host.capture, consumer.host.artifact, consumer.host.row = (
            self.host.capture, self.host.delivery, self.host.row,
        )
        consumer.host.cutoff = test_stored_capture.COMMITTED
        ref = consumer.publish()
        check = artifacts.StoredArtifactCheck(self.host.read, self.host.selector)
        self.host.result = dict(verified=False, scope=self.good["scope"], status="missing")
        with self.assertRaises(artifacts.StoredFileMissing):
            consumer.consume(ref, stored_artifact=check)
        consumer.convert.assert_not_called()
        self.host.result = self.good
        result, source = consumer.consume(ref, stored_artifact=check)
        consumer.convert.assert_called_once()
        self.assertEqual(consumer.resolve.call_count, 2)
        self.assertEqual(len(self.host.reads), 2)
        self.assertEqual([row["status"] for row in consumer.receipts], ["rejected", "verified"])
        result.export_observation(parents=[source])
        self.assertIn("registered_fields_at_stored_record_index", result.receipt["input_checks"])
