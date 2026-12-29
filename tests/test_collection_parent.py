"""A verified fingerprint alone does not establish the producer's domain contract."""

from copy import deepcopy
from dataclasses import replace
import unittest
from unittest.mock import Mock

from palamedes_observe import fingerprint
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.modules import Module, Outcome, SourcePolicy, run_module
import test_module_contract
import test_stored_capture


class ParentCheckTests(unittest.TestCase):
    def test_domain_required_and_projections_never_gain_access_to_a_private_output(self):
        consumer = Module("review", "1", (), self.fail, self.fail)
        with self.assertRaises(TypeError):
            replace(consumer, upstream_domain="source", check_parent=True)
        for settings in ({}, dict(upstream_domain="source", consumes_observation=True),
                         dict(upstream_domain="source", consumes_observation_set=True)):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                replace(consumer, check_parent=self.fail, **settings)

    def test_check_runs_after_policy_before_host_work_and_cannot_change_input(self):
        records = []
        producer = Module("source", "1", (), lambda *_: {"secret": ["unmodified"]}, lambda *_: ("item",))
        parent = run_module(producer, "read", {}, record=records.append)
        original = deepcopy(parent)
        seen = []

        def check(receipt, output):
            seen.append((receipt.pop("version"), output["secret"].pop()))
            return verdict

        convert = Mock(side_effect=lambda inputs, _: inputs["upstream"])
        preflight = Mock(return_value=None)
        consumer = Module("review", "1", (), convert, lambda *_: ("receipt",),
                          upstream_domain="source", check_parent=check, check_input=preflight)
        incompatible = replace(consumer, source_policy=SourcePolicy((("source", "2"),)))
        with self.assertRaisesRegex(ValueError, "upstream"):
            run_module(incompatible, "verify", {}, parent=parent, record=records.append)
        self.assertFalse(seen)
        for verdict in (False, 0, 1, (), "passed"):
            with self.subTest(verdict=verdict), self.assertRaisesRegex(ValueError, "parent rejected"):
                run_module(consumer, "verify", {}, parent=parent, record=records.append)
            self.assertEqual((records[-1]["phase"], records[-1]["status"]), ("input", "rejected"))
        preflight.assert_not_called()
        convert.assert_not_called()
        for verdict in (True, None):
            outcome = run_module(consumer, "verify", {}, parent=parent, record=records.append)
            self.assertEqual(outcome.output, original.output)
            self.assertEqual(outcome.receipt["parent_id"], parent.receipt_id)
        self.assertEqual(seen, [("1", "unmodified")] * 7)
        self.assertEqual(parent, original)
        self.assertNotIn("secret", str(records))


class CollectionParentTests(unittest.TestCase):
    def setUp(self):
        self.host = test_module_contract.CaptureTests()
        self.host.setUp()
        self.adapter = Mock(side_effect=self.host.from_capture)
        self.source = run_module(collection_module(self.host.verify_link), "read",
                                 dict(capture=self.host.capture, artifact=self.host.artifact),
                                 record=self.host.records.append)

    def reject(self, source, *, updates=None, receipt_fields=None, **kwargs):
        output = {**source.output, **(updates or {})}
        receipt = dict(source.receipt, output_id=fingerprint(output), **(receipt_fields or {}))
        changed = Outcome(receipt, output, fingerprint(receipt))
        inputs = dict(row=self.host.row, cutoff=self.host.cutoff)
        with self.assertRaises(ValueError):
            run_module(quant_module(self.adapter, **kwargs), "verify", inputs, parent=changed,
                       record=self.host.records.append)
        self.assertEqual((self.host.records[-1]["phase"], self.host.records[-1]["status"]), ("input", "rejected"))
        self.adapter.assert_not_called()

    def test_same_version_requires_root_capture_ids_and_actual_record_checks(self):
        for change in (dict(input_checks=["other"]), dict(input_checks=["captured_record_against_content_hash"]),
                       dict(parent_id="d" * 64), dict(evidence_ids=["unrelated"]),
                       dict(evidence_ids=list(reversed(self.source.receipt["evidence_ids"])))):
            with self.subTest(change=change):
                self.reject(self.source, receipt_fields=change)
        self.reject(self.source, updates=dict(position={"record_values": {}}))

    def test_missing_or_conflicting_metadata_is_rejected(self):
        for name in ("capture", "report", "position"):
            parent = deepcopy(self.source)
            del parent.output[name]
            self.reject(parent)
        for change in (dict(linked=False), dict(missing_links=["unknown"]), dict(status="failed"),
                       dict(sample_capture_id="another"), dict(artifact_count=True),
                       dict(capture_count=1.0), dict(sample_checksum=None)):
            with self.subTest(change=change):
                self.reject(self.source, updates=dict(report=dict(self.source.output["report"], **change)))

    def test_link_counts_are_integers_at_the_producer_too(self):
        for count in (True, 1.0, "1", 0):
            def verify(**kwargs):
                return dict(self.host.verify_link(), artifact_count=count)
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, "Unverified capture"):
                run_module(collection_module(verify), "read",
                           dict(capture=self.host.capture, artifact=self.host.artifact),
                           record=self.host.records.append)
            self.assertEqual(self.host.records[-1]["phase"], "verify")

    def test_delivery_must_still_match_before_the_file_reader_runs(self):
        host = test_stored_capture.StoredCaptureTests()
        host.setUp()
        self.host.row, self.host.cutoff = host.row, test_stored_capture.COMMITTED
        parent = run_module(collection_module(self.host.verify_link), "read",
                            dict(capture=host.capture, artifact=host.delivery), record=host.receipts.append)
        reader = Mock(side_effect=host.read)
        check = test_stored_capture.StoredArtifactCheck(reader, host.selector)
        for change in (dict(storage_uri="file:///other"), dict(checksum="b" * 64),
                       dict(metadata_committed_at="2026-01-01T00:00:00Z"),
                       dict(size_bytes=True), dict(transfer_status="missing")):
            with self.subTest(change=change):
                self.reject(parent, updates=dict(delivery=dict(parent.output["delivery"], **change)),
                            stored_artifact=check)
        reader.assert_not_called()
