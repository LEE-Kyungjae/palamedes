"""Bind one private usage record to all results of an ordered capture batch."""

from copy import deepcopy
from dataclasses import replace
import json
import unittest

from palamedes_observe import fingerprint
from palamedes_sdk.capture_batch import CaptureBatch, capture_batch_id, summarize_capture_review
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.expert_review import preview_module_prompt
from palamedes_sdk.review_usage import ReviewResponse, prepare_metered_review
import test_capture_batch
from test_expert_review import StageProvider


def _metered(module, request, *, resume=False, usage=7, repair=False):
    provider, saved = StageProvider(repair=repair), []

    def invoke(stage, inputs):
        answer = provider(stage, inputs)
        return ReviewResponse(answer, {"total_tokens": usage}) if usage is not None else answer

    result = prepare_metered_review(
        module, request, invoke, expected_preview=preview_module_prompt(module, request, depth=2),
        checkpoint=saved.append,
    )
    if not resume:
        return result
    state = json.loads(json.dumps(saved[1]))
    preview = preview_module_prompt(module, request, depth=2, resume=state["checkpoint"])
    return prepare_metered_review(module, request, invoke, resume=state, expected_preview=preview,
                                  expected_resume_id=fingerprint(state))


def _report(module, review, batch, **overrides):
    options = dict(expected_batch_id=capture_batch_id(batch), expected_usage_id=fingerprint(review.usage))
    return summarize_capture_review(module, review, batch, **{**options, **overrides})


def _resign(batch, key):
    outcome, source = batch.by_evidence[key]
    outcome.receipt.update(parent_id=fingerprint(source), output_id=fingerprint(outcome.output))
    batch.by_evidence[key] = replace(outcome, receipt_id=fingerprint(outcome.receipt)), source


class BatchUsageTests(unittest.TestCase):
    def setUp(self):
        host = self.host = test_capture_batch.CaptureBatchTests()
        host.setUp()
        self.collection, self.quant = collection_module(host.verify), quant_module(host.convert)
        self.source = _metered(self.collection, "Source Capture", usage=None)
        self.evidence = _metered(self.quant, "Point-in-Time Analysis", resume=True, repair=True)
        self.items = host.a, host.b, host.a
        self.batch = host.submit_batch(*self.items, collection_review=self.source.review,
                                       quant_review=self.evidence.review)
        self.a, self.b = self.batch.by_evidence

    def test_count_each_review_once_after_resume_even_with_retries(self):
        before = deepcopy(self.batch)
        report = _report(self.quant, self.evidence, self.batch)
        self.assertEqual(self.batch, before)
        self.assertEqual((report["submissions"], report["unique_results"], report["receipts_checked"]), (3, 2, 2))
        self.assertTrue(report["batch_id_checked"] and report["outcome_checked"] and report["usage_id_checked"])
        self.assertEqual(report["review_stages"], "D1 D2 D5 D6 D7 D6b".split())
        self.assertEqual(report["new"], dict(calls=4, total_tokens=28, known_tokens=28, unreported_calls=0))
        self.assertEqual(report["reused"], dict(calls=2, total_tokens=14, known_tokens=14, unreported_calls=0))
        self.assertEqual((self.host.verify.call_count, self.host.convert.call_count, len(self.host.records)), (2, 2, 4))
        self.assertFalse(report["execution_authority_issued"])
        for private in (self.a, self.b, "record|sample", self.host.a.row["claim"], "invocation_id",
                        self.host.a.artifact["storage_uri"], "module_preview_id", "Check Point-in-Time"):
            self.assertNotIn(private, json.dumps(report))

    def test_partial_usage_counts_each_stage_once(self):
        module, request = self.quant, "Point-in-Time Analysis"
        provider = StageProvider()
        reports = iter([{"prompt_tokens": 3}, {"completion_tokens": 4}, {"total_tokens": 7}, None])
        review = prepare_metered_review(
            module, request, lambda stage, data: ReviewResponse(provider(stage, data), next(reports)),
            expected_preview=preview_module_prompt(module, request, depth=2),
        )
        batch = self.host.submit_batch(*self.items, collection_review=self.source.review, quant_review=review.review)
        report = _report(module, review, batch)
        self.assertEqual((report["submissions"], report["unique_results"], report["new"]["calls"]), (3, 2, 4))
        self.assertEqual(report["token_bounds"]["new"], dict(lower_bound_tokens=14, partial_calls=2, missing_calls=1))
        self.assertIsNone(report["new"]["total_tokens"])
        self.assertNotIn("invocation_id", json.dumps(report))

    def test_summary_preserves_unknown_counts_and_receipt_scope(self):
        source = _report(self.collection, self.source, self.batch)
        self.assertEqual(source["new"], dict(calls=4, total_tokens=None, known_tokens=None, unreported_calls=4))
        self.assertEqual((source["outcome_checked"], source["receipts_checked"]), (False, 2))
        self.assertEqual(source["domain"], "collection")
        self.assertTrue(source["preview_checked"] and source["usage_id_checked"])
        self.assertNotIn("usage", str(self.host.records))

    def test_each_producer_can_verify_its_own_review_independently(self):
        for module, review, other, wrong in (
            (self.collection, self.source, self.quant, self.evidence),
            (self.quant, self.evidence, self.collection, self.source),
        ):
            batch = self.host.submit_batch(*self.items, **{module.domain + "_review": review.review})
            self.assertEqual(_report(module, review, batch)["receipts_checked"], 2)
            with self.assertRaises(ValueError):
                _report(other, wrong, batch)
            with self.assertRaises(ValueError):
                _report(module, wrong, batch)
            with self.assertRaises(ValueError):
                _report(replace(module, domain="planning"), review, batch)

    def test_batch_digest_is_stable_across_mapping_order_and_independent_calls(self):
        digest = capture_batch_id(self.batch)
        shuffled = replace(self.batch, by_evidence=dict(reversed(self.batch.by_evidence.items())))
        self.assertEqual(capture_batch_id(shuffled), digest)
        again = self.host.submit_batch(*self.items, collection_review=self.source.review,
                                       quant_review=self.evidence.review)
        self.assertEqual(capture_batch_id(again), digest)
        self.assertEqual(self.host.verify.call_count, 4)
        repeated = _metered(self.quant, "Point-in-Time Analysis", resume=True, repair=True)
        self.assertEqual(repeated.review, self.evidence.review)
        self.assertNotEqual(fingerprint(repeated.usage), fingerprint(self.evidence.usage))
        with self.assertRaises(ValueError):
            _report(self.quant, repeated, again, expected_usage_id=fingerprint(self.evidence.usage))

    def test_refuse_omissions_reordering_and_extra_results(self):
        a, b = self.a, self.b
        digest = capture_batch_id(self.batch)
        for order in ((a, b), (a, a, b), (b, a, a), (a, b, a, b)):
            changed = replace(self.batch, evidence_ids=order)
            self.assertNotEqual(capture_batch_id(changed), digest)
            with self.assertRaisesRegex(ValueError, "trusted ID"):
                _report(self.quant, self.evidence, changed, expected_batch_id=digest)
        single = self.host.submit_batch(self.host.a, collection_review=self.source.review,
                                        quant_review=self.evidence.review)
        with self.assertRaisesRegex(ValueError, "trusted ID"):
            _report(self.collection, self.source, single, expected_batch_id=digest)
        for values in (single.by_evidence, dict(self.batch.by_evidence, extra=single.by_evidence[a])):
            with self.assertRaises(ValueError):
                capture_batch_id(replace(self.batch, by_evidence=values))

    def test_unreviewed_batches_have_ids_but_no_claim_to_usage(self):
        batch = self.host.submit_batch(*self.items)
        self.assertNotEqual(capture_batch_id(batch), capture_batch_id(self.batch))
        for module, review in ((self.collection, self.source), (self.quant, self.evidence)):
            with self.assertRaisesRegex(ValueError, "reviewed prompt"):
                _report(module, review, batch)

    def test_reject_replaced_rows_parents_and_reports(self):
        for target in ("parent", "receipt", "output", "usage"):
            batch, review = deepcopy((self.batch, self.evidence))
            result, source = batch.by_evidence[self.b]
            if target == "parent":
                source["output_id"] = "e" * 64
            elif target == "receipt":
                result.receipt["input_id"] = "e" * 64
            elif target == "output":
                result.output["value"] += 1
            else:
                review.usage["calls"][-1]["total_tokens"] += 1
            with self.subTest(target=target), self.assertRaises(ValueError):
                summarize_capture_review(self.quant, review, batch, expected_batch_id=capture_batch_id(self.batch),
                                         expected_usage_id=fingerprint(self.evidence.usage))

    def test_receipts_must_match_even_with_new_valid_fingerprints(self):
        for module, review in ((self.collection, self.source), (self.quant, self.evidence)):
            for name in ("module_prompt_id", "module_preview_id", "request_id", "guidance_id", "terms"):
                changed = deepcopy(self.batch)
                for key, (result, source) in changed.by_evidence.items():
                    receipt = source if module is self.collection else result.receipt
                    receipt[name] = ["Other"] if name == "terms" else "c" * 64
                    _resign(changed, key)
                with self.subTest(host=module.domain, name=name), self.assertRaisesRegex(ValueError, "reviewed prompt"):
                    _report(module, review, changed)

    def test_reject_relabelled_evidence_and_checked_metadata(self):
        swapped = replace(self.batch, by_evidence=dict(zip((self.b, self.a), self.batch.by_evidence.values())))
        with self.assertRaises(ValueError):
            capture_batch_id(swapped)
        for field, value in (("metadata", None), ("metadata", {"checksum": "other"}), ("raw_capture_id", "other")):
            batch = deepcopy(self.batch)
            result, source = batch.by_evidence[self.b]
            result.output[field] = value
            _resign(batch, self.b)
            with self.subTest(field=field), self.assertRaises(ValueError):
                capture_batch_id(batch)

    def test_producer_versions_and_actual_file_checks_are_required(self):
        for version in ("3", "99"):
            batch = deepcopy(self.batch)
            batch.by_evidence[self.b][0].receipt["version"] = version
            _resign(batch, self.b)
            with self.assertRaises(ValueError):
                capture_batch_id(batch)
        batch = deepcopy(self.batch)
        batch.by_evidence[self.b][1]["version"] = "99"
        _resign(batch, self.b)
        with self.assertRaises(ValueError):
            capture_batch_id(batch)

    def test_mixed_reviews_fail_even_with_a_fresh_batch_id(self):
        changed = _metered(self.quant, "Point-in-Time Analysis again")
        batch = self.host.submit_batch(*self.items, collection_review=self.source.review, quant_review=changed.review)
        with self.assertRaisesRegex(ValueError, "reviewed prompt"):
            _report(self.quant, self.evidence, batch)
        batch.by_evidence[self.b] = self.batch.by_evidence[self.b]
        with self.assertRaisesRegex(ValueError, "prompt settings"):
            capture_batch_id(batch)

    def test_empty_and_malformed_results_fail_closed(self):
        pair = self.batch.by_evidence[self.a]
        for bad in [None, {}, CaptureBatch((), {}), CaptureBatch([self.a], {self.a: pair}),
                    CaptureBatch(([],), {}), CaptureBatch((" ",), {" ": pair}), CaptureBatch((self.a,), None)]:
            with self.assertRaises(ValueError):
                capture_batch_id(bad)
        for invalid in (None, (), [*pair], pair[::-1], (None, {}), (pair[0], None), pair + (None,)):
            with self.assertRaises(ValueError):
                capture_batch_id(CaptureBatch((self.a,), {self.a: invalid}))
