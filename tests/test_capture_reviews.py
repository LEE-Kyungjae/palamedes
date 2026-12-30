"""Collection and Quant each own their review. Neither travels in a capture reference."""

from copy import deepcopy
from dataclasses import replace
import unittest
from unittest.mock import Mock

from palamedes_observe import fingerprint
from palamedes_sdk.capture_batch import capture_batch_to_quant
from palamedes_sdk.evidence_modules import capture_to_quant, collection_module, quant_module
from palamedes_sdk.expert_prompt import SelectionContext
from palamedes_sdk.expert_review import ModuleReview, prepare_module_prompt, preview_module_prompt, verify_module_prompt
from palamedes_sdk.recording import RecordRejectedError
import test_capture_batch
import test_capture_reference
from test_expert_review import StageProvider


def _review(module, request):
    selection = SelectionContext(candidate_limit=1)
    settings = dict(depth=2, selection=selection, max_calls=5, reserved_calls=1)
    preview = preview_module_prompt(module, request, **settings)
    packet = prepare_module_prompt(module, request, StageProvider(), expected_preview=preview, **settings)
    return ModuleReview(request, packet, preview, selection)


class CaptureReviewTests(unittest.TestCase):
    def setUp(self):
        self.ref = test_capture_reference.CaptureReferenceTests()
        self.ref.setUp()
        self.batch = test_capture_batch.CaptureBatchTests()
        self.batch.setUp()
        self.host = self.ref.host
        self.host.row["revision"] = "v1"
        self.raw = self.host.capture, self.host.artifact, self.host.row
        self.collect = collection_module(self.ref.link)
        self.quant = quant_module(self.ref.convert)
        self.first = _review(self.collect, "원본 수집과 저장소 대조를 검토해")
        self.second = _review(self.quant, "Point-in-Time Analysis and look-ahead bias")
        self.pair = dict(collection_review=self.first, quant_review=self.second)

    def transfer(self, **options):
        return capture_to_quant(*self.raw, cutoff=self.host.cutoff, verify_link=self.ref.link,
                                from_capture=self.ref.convert, record=self.ref.receipts.append, **options)

    def test_reference_and_direct_receipts_match_with_independent_host_choices(self):
        for first in (None, self.first):
            for second in (None, self.second):
                with self.subTest(collection=bool(first), quant=bool(second)):
                    ref = self.ref.publish(collection_review=first)
                    self.assertEqual(set(ref), {"contract", "reference_id"})
                    result, parent = self.ref.consume(ref, quant_review=second)
                    direct = self.transfer(collection_review=first, quant_review=second)
                    self.assertEqual(direct, result)
                    self.assertEqual(parent, self.ref.receipts[-2])
                    self.assertEqual("module_preview_id" in parent, first is not None)
                    self.assertEqual("module_preview_id" in result.receipt, second is not None)
                    projection = result.export_observation(parents=[parent])
                    for marker in (self.first.request, self.second.request, "stages", "reviewed_prompt"):
                        self.assertNotIn(marker, str(projection))
                    if first:
                        source, _ = self.ref.snapshots[ref["reference_id"]]
                        verify_module_prompt(self.collect, first.request, first.packet, selection=first.selection,
                                             expected_preview=first.expected_preview, outcome=source)
                    if second:
                        verify_module_prompt(self.quant, second.request, second.packet, selection=second.selection,
                                             expected_preview=second.expected_preview, outcome=result)
        self.assertEqual(len(self.ref.snapshots), 2)
        self.assertNotIn(self.first.request, repr(self.first))

    def test_invalid_review_prevents_private_callbacks_and_iteration(self):
        consumed = []

        def rows():
            consumed.append(True)
            yield self.batch.a

        bad = (self.first, {}, replace(self.second, request="changed"), replace(self.second, packet=None),
               replace(self.second, expected_preview=None), replace(self.second, selection=SelectionContext()),
               replace(self.second, expected_preview=self.first.expected_preview))
        message = {"contract": "palamedes-capture-reference/1", "reference_id": "a" * 64}
        with self.assertRaises(ValueError):
            self.ref.publish(collection_review=self.second)
        for review in bad:
            with self.subTest(review=review):
                with self.assertRaises(ValueError):
                    self.transfer(collection_review=self.first, quant_review=review)
                with self.assertRaises(ValueError):
                    self.ref.consume(message, quant_review=review)
                with self.assertRaises(ValueError):
                    capture_batch_to_quant(rows(), **self.batch.options, quant_review=review)
        for callback in self.ref.link, self.ref.convert, self.ref.resolve, self.batch.verify, self.batch.convert:
            callback.assert_not_called()
        self.assertFalse(consumed or self.ref.snapshots or self.ref.receipts or self.host.records or self.batch.records)

    def test_generator_and_recorder_cannot_replace_the_batch_review(self):
        expected = deepcopy(self.pair)

        def submit():
            self.second.packet.clear()
            yield self.batch.a
            yield self.batch.b
            yield self.batch.a

        def persist(receipt):
            self.first.expected_preview.clear()
            self.batch.records.append(receipt)

        results = self.batch.submit_batch(self.batch.a, self.batch.b, self.batch.a, **expected)
        self.batch.records.clear()
        actual = capture_batch_to_quant(submit(), **dict(self.batch.options, record=persist), **self.pair)
        self.assertEqual(actual, results)
        self.assertEqual(len(self.batch.records), 4)
        for field, offset in (("collection_review", 0), ("quant_review", 1)):
            hashes = {r["module_preview_id"] for r in self.batch.records[offset::2]}
            self.assertEqual(hashes, {fingerprint(expected[field].expected_preview)})

    def test_review_does_not_bypass_recorder_or_access_checks(self):
        store = Mock(return_value=False)
        with self.assertRaises(RecordRejectedError):
            self.ref.publish(collection_review=self.first, store=store)
        store.assert_called_once()
        ref = self.ref.publish(collection_review=self.first)
        with self.assertRaises(ValueError):
            self.ref.consume(ref, quant_review=self.second, cutoff="2000-01-01T00:00:00Z")
        self.ref.convert.assert_not_called()
        self.assertEqual(self.ref.receipts[-1]["phase"], "input")
        with self.assertRaises(RecordRejectedError):
            self.ref.consume(ref, quant_review=self.second, record=lambda _: False)
        self.assertEqual(self.ref.convert.call_count, 1)

    def test_resolver_cannot_change_the_approved_conversion_after_preflight(self):
        message = self.ref.publish(collection_review=self.first)
        expected = fingerprint(self.second.expected_preview)

        def fetch(key):
            self.second.expected_preview.clear()
            return self.ref.snapshots[key]

        outcome, _ = self.ref.consume(message, quant_review=self.second, resolve=fetch)
        self.assertEqual(outcome.receipt["module_preview_id"], expected)
