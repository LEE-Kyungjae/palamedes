"""Independent collection and investment hosts share a reference, never a claimed authorization."""

from copy import deepcopy
from dataclasses import asdict
import json
import unittest
from unittest.mock import Mock

from palamedes_observe import fingerprint
from palamedes_sdk.capture_reference import capture_for_quant, quant_from_reference
from palamedes_sdk.dataground_artifacts import StoredArtifactCheck
from palamedes_sdk.evidence_modules import capture_to_quant
from palamedes_sdk.modules import Observation, Outcome, verify_receipt_chain
import test_module_contract
import test_stored_capture


class CaptureReferenceTests(unittest.TestCase):
    def setUp(self):
        self.host = test_module_contract.CaptureTests()
        self.host.setUp()
        self.snapshots, self.receipts = {}, []
        self.link = Mock(side_effect=self.host.verify_link)
        self.convert = Mock(side_effect=self.host.from_capture)
        self.resolve = Mock(side_effect=self.snapshots.__getitem__)

    def publish(self, **kwargs):
        defaults = dict(verify_link=self.link, record=self.host.records.append,
                        store=lambda key, source, row: self.snapshots.__setitem__(key, (source, row)))
        return capture_for_quant(self.host.capture, self.host.artifact, self.host.row, **{**defaults, **kwargs})

    def consume(self, message, **kwargs):
        defaults = dict(cutoff=self.host.cutoff, from_capture=self.convert,
                        record=self.receipts.append, resolve=self.resolve)
        return quant_from_reference(message, **{**defaults, **kwargs})

    def test_wire_is_only_a_reference_and_replay_matches_the_combined_path(self):
        direct = []
        host = self.host
        host.row["extra"] = {"operator": "private"}
        self.link.side_effect = lambda **kw: dict(host.verify_link(), note="host-only")
        message = json.loads(json.dumps(self.publish()))
        self.assertEqual(set(message), {"contract", "reference_id"})
        key = message["reference_id"]
        self.assertRegex(key, r"^[0-9a-f]{64}$")
        self.assertEqual(message["contract"], "palamedes-capture-reference/1")
        source, row = self.snapshots[key]
        self.assertEqual(source.receipt, host.records[0])
        self.assertEqual(source.output["report"]["note"], "host-only")
        # Simulate a host reopening its private snapshot on another process.
        stored = json.loads(json.dumps(dict(source=asdict(source), row=row)))
        self.snapshots[key] = Outcome(**stored["source"]), stored["row"]
        outcome, parent = self.consume(message)
        self.assertEqual(self.link.call_count, 1)
        self.assertEqual(self.convert.call_count, 1)
        self.assertEqual(self.receipts, [outcome.receipt])
        verify_receipt_chain([parent, outcome.receipt], outcome.receipt_id)
        combined = capture_to_quant(host.capture, host.artifact, host.row, cutoff=host.cutoff,
                                    verify_link=self.link, from_capture=host.from_capture, record=direct.append)
        self.assertEqual(outcome, combined)
        self.assertEqual(direct, [parent, *self.receipts])
        packet = outcome.export_observation(parents=[parent])
        observation = Observation.from_dict(packet).checked_observation("quant")
        self.assertEqual(observation["statement"], host.row["claim"])
        for value in ("private", "host-only", host.artifact["storage_uri"], "reference_id"):
            self.assertNotIn(value, json.dumps(packet))
        parent.clear()
        self.assertEqual(self.consume(message)[1], direct[0])

    def test_invalid_messages_stop_before_resolution(self):
        message = self.publish()
        for invalid in (None, [], {}, dict(message, contract="future"), dict(message, row=self.host.row),
                        dict(message, execution_authority_issued=False), dict(message, use={}),
                        *(dict(message, reference_id=v) for v in (False, 1, [], {}, "A" * 64, "../x", "a" * 63))):
            with self.subTest(message=invalid), self.assertRaisesRegex(ValueError, "reference"):
                self.consume(invalid)
        with self.assertRaises(TypeError):
            self.consume(message, record=None)
        with self.assertRaises(TypeError):
            self.consume(message, resolve=None)
        self.resolve.assert_not_called()
        self.convert.assert_not_called()
        self.assertFalse(self.receipts)

    def test_wrong_resolution_changed_data_and_missing_rows(self):
        first = self.publish()
        key = first["reference_id"]
        source, row = self.snapshots[key]
        self.host.row.update(value=101)
        revised = self.publish()
        self.host.capture.update(source_id="different")
        other = self.publish()
        self.assertEqual(len({item["reference_id"] for item in (first, revised, other)}), 3)
        for value in (None, (), (source, row, row), ({}, row), (source, None),
                      (source, dict(row, value=100.0)), (source, dict(row, claim="replaced")),
                      self.snapshots[other["reference_id"]], self.snapshots[revised["reference_id"]]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.consume(first, resolve=lambda _: value)
        self.assertFalse(self.receipts)
        source.output["report"]["linked"] = False
        with self.assertRaisesRegex(ValueError, "outcome"):
            self.consume(first)
        self.assertEqual(self.receipts[-1]["phase"], "input")
        with self.assertRaises(KeyError):
            self.consume(dict(first, reference_id="f" * 64))
        with self.assertRaises(PermissionError):
            self.consume(first, resolve=Mock(side_effect=PermissionError("no access")))
        self.convert.assert_not_called()

    def test_snapshots_precede_callbacks_and_host_failures_do_not_return_references(self):
        original = deepcopy(self.host.row)
        first = self.publish(record=lambda _: self.host.row.clear())
        self.assertEqual(self.snapshots[first["reference_id"]][1], original)
        self.consume(first, record=lambda _: self.snapshots.clear())
        self.assertFalse(self.snapshots)
        self.host.row = original
        with self.assertRaises(TypeError):
            self.publish(store=None)
        self.assertEqual(self.link.call_count, 1)
        with self.assertRaises(OSError):
            self.publish(store=Mock(side_effect=OSError("offline")))
        with self.assertRaisesRegex(ValueError, "store rejected"):
            self.publish(store=Mock(return_value=False))
        blocked = Mock()
        for bad in ({"_source_capture_id": "other"}, {"value": float("nan")}, {"known_at": "2027-01-01T01:00:00Z"},
                    {"claim": ""}, {"quality_status": "quarantined"}, {"extra": {1: True}}):
            self.host.row = dict(original, **bad)
            with self.subTest(change=bad), self.assertRaises(ValueError):
                self.publish(store=blocked)
        blocked.assert_not_called()

    def test_recheck_cutoff_grant_and_storage_on_every_use(self):
        storage = test_stored_capture.StoredCaptureTests()
        storage.setUp()
        self.host.capture, self.host.artifact, self.host.row = storage.capture, storage.delivery, storage.row
        self.host.cutoff = test_stored_capture.COMMITTED
        self.host.capture.update(license_policy="entitlement:demo", record_index=1)
        record = dict(self.host.row, _source_artifacts=[deepcopy(self.host.artifact)], internal="pre-staging")
        self.host.capture["content_hash"] = fingerprint(record)
        reference = self.publish(capture_record=record)
        self.assertNotIn("pre-staging", str(self.snapshots))
        self.assertEqual(self.host.records[0]["input_checks"], ["captured_record_against_content_hash"])
        grant = dict(provider="lab", dataset_id="stocks", entitlement_id="demo",
                     registered_at=self.host.cutoff, effective_at=self.host.cutoff,
                     expires_at="2026-01-05T00:00:00Z", permitted_purposes=["research"])
        authorize = Mock(return_value=grant)
        checked = StoredArtifactCheck(storage.read, storage.selector)
        use = dict(provider="lab", dataset_id="stocks", purpose="research", as_of=self.host.cutoff)
        options = dict(stored_artifact=checked, require_entitlement=authorize, use=use)
        with self.assertRaisesRegex(ValueError, "cutoff"):
            self.consume(reference, cutoff="2026-01-03T00:05:59.999999999Z", **options)
        with self.assertRaises(PermissionError):
            self.consume(reference, stored_artifact=checked)
        authorize.assert_not_called()
        self.assertFalse(storage.reads)
        outcome, parent = self.consume(reference, **options)
        self.assertEqual(outcome.receipt["version"], "3")
        self.assertEqual(outcome.receipt["input_checks"], [
            "stored_bytes_against_registered_metadata", "registered_fields_at_stored_record_index"])
        with self.assertRaises(ValueError):
            outcome.export_observation(parents=[parent])
        use.update(as_of=grant["expires_at"])
        with self.assertRaises(PermissionError):
            self.consume(reference, **options)
        self.assertEqual((authorize.call_count, len(storage.reads)), (2, 1))
        use.update(as_of=self.host.cutoff)
        storage.result.update(verified=False)
        with self.assertRaisesRegex(ValueError, "Stored bytes"):
            self.consume(reference, **options)
        self.assertEqual((authorize.call_count, len(storage.reads)), (3, 2))
        self.assertEqual((self.link.call_count, self.convert.call_count), (1, 1))
