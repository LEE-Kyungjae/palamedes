"""Exercise usage accounting independently of prompt execution and evidence transport."""

from copy import deepcopy
from dataclasses import asdict, replace
import json
import unittest
from unittest.mock import Mock

from palamedes_observe import fingerprint
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.expert_prompt import SelectionContext
from palamedes_sdk.expert_review import ModuleReview, prepare_module_prompt, preview_module_prompt
from palamedes_sdk.recording import RecordRejectedError
from palamedes_sdk.review_summary import summarize_module_prompt
from palamedes_sdk.review_usage import (
    MeteredReview, ReviewResponse, prepare_metered_review, summarize_metered_review,
)
import test_capture_reference
from test_expert_review import StageProvider
from test_review_term_limit import CAPTURE, TIME, NarrowingProvider


def _roundtrip(data):
    return json.loads(json.dumps(data, sort_keys=True))


def _meter(provider, usage):
    def invoke(stage, inputs):
        return ReviewResponse(provider(stage, inputs), usage)
    return invoke


def _summary(module, result, **options):
    return summarize_metered_review(module, result, expected_usage_id=fingerprint(result.usage), **options)


def _quant(**options):
    module = quant_module(None)
    request = "백테스트와 브라이어 점수"
    return module, request, preview_module_prompt(module, request, **options)


class MeteredReviewTests(unittest.TestCase):
    def test_all_prefixes_and_completed_reviews_keep_wire_equivalence(self):
        for module, request, term in (
            (collection_module(None), "원본 수집과 중복 수집", CAPTURE),
            (quant_module(None), "백테스트와 브라이어 점수", TIME),
        ):
            for full in (False, True):
                options = dict(depth=4, diagnostic=True, term_limit=1, reserved_calls=2, max_calls=11, full=full)
                original = preview_module_prompt(module, request, **options)
                choose = dict(choice={"terms": [term]}, repair=not full)
                native, saved = [], []
                packet = prepare_module_prompt(module, request, NarrowingProvider(**choose),
                                               checkpoint=native.append, **options)
                result = prepare_metered_review(
                    module, request, _meter(NarrowingProvider(**choose), {"total_tokens": 7}),
                    expected_preview=original, checkpoint=saved.append,
                )
                self.assertEqual(len(saved), 9)
                self.assertEqual(native, [entry["checkpoint"] for entry in saved])
                self.assertEqual(result.review.packet, packet)
                self.assertNotIn("calls", summarize_module_prompt(module, request, packet))
                self.assertEqual(_summary(module, result)["new"]["total_tokens"], 63)
                for count, entry in enumerate(saved, 1):
                    with self.subTest(module=module.domain, full=full, count=count):
                        preview = preview_module_prompt(module, request, resume=entry["checkpoint"], **options)
                        provider, writes = NarrowingProvider(**choose), []
                        resumed = prepare_metered_review(
                            module, request, _meter(provider, {"prompt_tokens": 2, "completion_tokens": 3}),
                            expected_preview=_roundtrip(preview), resume=_roundtrip(entry),
                            expected_resume_id=fingerprint(entry), checkpoint=writes.append,
                        )
                        self.assertEqual(resumed.review.packet, packet)
                        self.assertEqual(len(writes), 9 - count)
                        self.assertEqual(resumed.usage["calls"][:count], entry["calls"])
                        summary = _summary(module, resumed)
                        self.assertTrue(summary["preview_checked"] and summary["usage_id_checked"])
                        self.assertFalse(summary["execution_authority_issued"])
                        self.assertEqual(summary["review_stages"][count:], provider.calls)
                        self.assertEqual([c["reused"] for c in summary["calls"]], [True] * count + [False] * (9 - count))
                        self.assertEqual(summary["new"]["total_tokens"], 5 * (9 - count))
                        self.assertEqual(summary["reused"]["total_tokens"], 7 * count)
                        self.assertEqual(summary["max_calls"], 11)

    def test_native_resume_never_infers_usage(self):
        module, request, _ = _quant(depth=2)
        native, saved = [], []
        prepare_module_prompt(module, request, StageProvider(), depth=2, checkpoint=native.append)
        preview = preview_module_prompt(module, request, depth=2, resume=native[1])
        result = prepare_metered_review(
            module, request, _meter(StageProvider(), {"total_tokens": 3}),
            resume=native[1], expected_preview=preview, checkpoint=saved.append,
        )
        self.assertEqual(_summary(module, result)["reused"], {
            "calls": 2, "unreported_calls": 2, "known_tokens": None, "total_tokens": None,
        })
        later = preview_module_prompt(module, request, depth=2, resume=saved[0]["checkpoint"])
        resumed = prepare_metered_review(
            module, request, StageProvider(), resume=saved[0], expected_resume_id=fingerprint(saved[0]),
            expected_preview=later,
        )
        summary = _summary(module, resumed)
        self.assertEqual(summary["reused"], dict(calls=3, unreported_calls=2, known_tokens=3, total_tokens=None))
        self.assertEqual(summary["new"], dict(calls=1, unreported_calls=1, known_tokens=None, total_tokens=None))

    def test_missing_totals_and_aliases_match_planning(self):
        reports = iter([
            {"input_tokens": 3, "output_tokens": 4, "cached_input_tokens": 3},
            {"prompt_tokens": 1, "completion_tokens": 4, "extra": "secret"},
            {"total_tokens": 11, "input_tokens": 3, "output_tokens": 4}, {"total_tokens": 0},
            {"total_tokens": True}, {"input_tokens": -2, "output_tokens": 4},
            {"output_tokens": 9}, None,
        ])
        provider, records = StageProvider(repair=True), []
        module, request, preview = _quant(depth=4)
        result = prepare_metered_review(
            module, request, lambda stage, inputs: ReviewResponse(provider(stage, inputs), next(reports)),
            expected_preview=preview, checkpoint=records.append,
        )
        summary = _summary(module, result)
        self.assertEqual([r["total_tokens"] for r in summary["calls"]], [7, 5, 11, 0, None, None, None, None])
        self.assertEqual(summary["new"], dict(calls=8, unreported_calls=4, known_tokens=23, total_tokens=None))
        self.assertEqual(summary["reused"]["total_tokens"], 0)
        self.assertNotIn("secret", json.dumps([summary, result.usage, records]))
        self.assertNotIn(request, repr(result))
        self.assertNotIn("secret", repr(ReviewResponse({"text": "secret"})))

    def test_independent_reviews_keep_distinct_calls(self):
        module, request, preview = _quant(depth=2)
        first, second = (prepare_metered_review(module, request, StageProvider(), expected_preview=preview)
                         for _ in range(2))
        self.assertEqual(first.review, second.review)
        self.assertEqual(_summary(module, first), _summary(module, second))
        ids = {r["invocation_id"] for item in (first, second) for r in item.usage["calls"]}
        self.assertEqual(len(ids), 8)

    def test_reject_relabelled_stages_and_untrusted_usage(self):
        module, request, preview = _quant(depth=2)
        result = prepare_metered_review(module, request, _meter(StageProvider(), {"total_tokens": 4}),
                                        expected_preview=preview)
        rows = result.usage["calls"]
        changed = deepcopy(result)
        changed.usage["calls"][0]["total_tokens"] += 1
        with self.assertRaises(ValueError):
            summarize_metered_review(module, changed, expected_usage_id=fingerprint(result.usage))
        for invalid in (rows[1:], rows[::-1], rows + rows[:1], None, "data", [{}] * 4):
            with self.assertRaises(ValueError):
                _summary(module, replace(result, usage=dict(result.usage, calls=invalid)))
        for change in (dict(total_tokens=True), dict(total_tokens=-1), dict(total_tokens=0.5),
                       dict(total_tokens="4"), dict(invocation_id=None, total_tokens=None), dict(stage="D7"),
                       dict(invocation_id=rows[1]["invocation_id"]), dict(invocation_id="x"), dict(reused=True)):
            changed = deepcopy(result)
            changed.usage["calls"][0].update(change)
            with self.assertRaises(ValueError):
                _summary(module, changed)
        for change in (dict(contract="other"), dict(module_prompt_id="wrong"), dict(module_preview_id="wrong"),
                       dict(reused=4)):
            with self.assertRaises(ValueError):
                _summary(module, replace(result, usage=dict(result.usage, **change)))

    def test_private_replay_precedes_any_call(self):
        module, request, preview = _quant(depth=2)
        saved = []
        prepare_metered_review(module, request, StageProvider(), expected_preview=preview, checkpoint=saved.append)
        prefix = saved[1]
        native = prefix["checkpoint"]
        approved = preview_module_prompt(module, request, depth=2, resume=native)
        tampered = deepcopy(prefix)
        tampered["calls"][0]["total_tokens"] = 123
        wrong = dict(prefix, calls=prefix["calls"][::-1])
        forbid = Mock(side_effect=AssertionError("Unexpected provider or checkpoint call"))
        for pre, state, pin in (
            (approved, None, None), (preview, prefix, fingerprint(prefix)), (approved, prefix, None),
            (approved, tampered, fingerprint(prefix)), (approved, wrong, fingerprint(wrong)),
            (approved, native, fingerprint(prefix)), (approved, saved[0], fingerprint(saved[0])),
            (approved, dict(native, steps=[]), None), (preview, None, fingerprint(prefix)),
            (dict(approved, domain="collection"), prefix, fingerprint(prefix)),
        ):
            with self.assertRaises(ValueError):
                prepare_metered_review(module, request, forbid, expected_preview=pre, resume=state,
                                        expected_resume_id=pin, checkpoint=forbid)
        forbid.assert_not_called()

    def test_repair_reservation_and_checkpoint_acknowledgement(self):
        module, request, preview = _quant(depth=2, max_calls=5, reserved_calls=1)
        provider, saved = StageProvider(repair=True), []
        with self.assertRaisesRegex(ValueError, "budget"):
            prepare_metered_review(module, request, provider, expected_preview=preview, checkpoint=saved.append)
        self.assertEqual(provider.calls, ["D1", "D2", "D5", "D6"])
        self.assertEqual(len(saved), 4)
        prefix = saved[-1]
        resume = dict(resume=prefix, expected_resume_id=fingerprint(prefix))
        for cap in (5, 7):
            approved = preview_module_prompt(module, request, depth=2, reserved_calls=1,
                                             max_calls=cap, resume=prefix["checkpoint"])
            if cap == 5:
                with self.assertRaisesRegex(ValueError, "budget"):
                    prepare_metered_review(module, request, provider, expected_preview=approved, **resume)
                self.assertEqual(len(provider.calls), 4)
            else:
                result = prepare_metered_review(module, request, provider, expected_preview=approved, **resume)
                self.assertEqual(_summary(module, result)["new"]["calls"], 2)
                self.assertEqual(provider.calls[4:], ["D7", "D6b"])

        async def deferred(state):
            return True

        provider = StageProvider()
        with self.assertRaises(TypeError):
            prepare_metered_review(module, request, provider, expected_preview=preview, checkpoint=deferred)
        self.assertFalse(provider.calls)
        for recorder in (lambda _: False, lambda _: 1, lambda state: deferred(state)):
            provider = StageProvider()
            with self.assertRaises(RecordRejectedError):
                prepare_metered_review(module, request, provider, expected_preview=preview, checkpoint=recorder)
            self.assertEqual(provider.calls, ["D1"])

    def test_disabled_local_and_unmatched_requests_never_invoke(self):
        forbid = Mock(side_effect=AssertionError("Unexpected provider call"))
        module, request, preview = _quant(depth=2, max_calls=3)
        for text, pre in ((request, None), (request, {}), (request, preview),
                          (request, preview_module_prompt(module, request, depth=0)),
                          (request, preview_module_prompt(module, request, depth=None)),
                          ("hello", preview_module_prompt(module, "hello", depth=4))):
            with self.assertRaises(ValueError):
                prepare_metered_review(module, text, forbid, expected_preview=pre)
        forbid.assert_not_called()

    def test_failed_provider_and_final_verdict(self):
        module, request, preview = _quant(depth=2)
        saved = []
        with self.assertRaises(RuntimeError):
            prepare_metered_review(module, request, StageProvider(fail_at="D2"),
                                    expected_preview=preview, checkpoint=saved.append)
        self.assertEqual([c["stage"] for c in saved[-1]["calls"]], ["D1"])
        provider = StageProvider()

        def malformed(stage, inputs):
            return ReviewResponse({} if stage == "D2" else provider(stage, inputs), {"total_tokens": 5})

        saved = []
        with self.assertRaisesRegex(ValueError, "D2"):
            prepare_metered_review(module, request, malformed, expected_preview=preview, checkpoint=saved.append)
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["calls"][0]["total_tokens"], 5)

        def fail_final(stage, inputs):
            if stage.startswith("D6"):
                return {"pass": False, "issues": ["private failure"]}
            return provider(stage, inputs)

        saved = []
        with self.assertRaises(ValueError) as raised:
            prepare_metered_review(module, request, fail_final, expected_preview=preview, checkpoint=saved.append)
        self.assertEqual(saved[-1]["calls"][-1]["stage"], "D6b")
        self.assertNotIn("private failure", str(raised.exception))
        with self.assertRaisesRegex(ValueError, "final review"):
            preview_module_prompt(module, request, depth=2, resume=saved[-1]["checkpoint"])

    def test_mutation_does_not_cross_calls(self):
        module, request, preview = _quant(depth=2)
        approved = deepcopy(preview)
        original = prepare_module_prompt(module, request, StageProvider(), depth=2)
        usage = {"total_tokens": 3}

        def mutate(state):
            state["calls"][0]["total_tokens"] += 100
            state["checkpoint"]["steps"].clear()
            usage["total_tokens"] += 1
            preview.clear()
            return True

        result = prepare_metered_review(module, request, _meter(StageProvider(), usage),
                                        expected_preview=preview, checkpoint=mutate)
        self.assertEqual(result.review.expected_preview, approved)
        self.assertEqual(result.review.packet, original)
        self.assertEqual([c["total_tokens"] for c in result.usage["calls"]], [3, 4, 5, 6])

    def test_receipt_and_reference_stay_private(self):
        ref = test_capture_reference.CaptureReferenceTests()
        ref.setUp()
        selection = SelectionContext(candidate_limit=1)
        collection, quant = collection_module(ref.link), quant_module(ref.convert)
        reviews = []
        for host, text in ((collection, "원본 수집과 중복 수집"), (quant, "백테스트와 브라이어 점수")):
            pre = preview_module_prompt(host, text, depth=2, selection=selection)
            result = prepare_metered_review(host, text, _meter(StageProvider(), {"total_tokens": 7}),
                                            expected_preview=pre, selection=selection)
            packet = prepare_module_prompt(host, text, StageProvider(), expected_preview=pre,
                                           depth=2, selection=selection)
            self.assertEqual(result.review, ModuleReview(text, packet, pre, selection))
            reviews.append(result)
        first, second = reviews
        message = ref.publish(collection_review=first.review)
        source, _ = ref.snapshots[message["reference_id"]]
        outcome, parent = ref.consume(message, quant_review=second.review)
        self.assertEqual(set(message), {"contract", "reference_id"})
        self.assertEqual(source.receipt, parent)
        wire = json.dumps([message, parent, outcome.receipt, outcome.export_observation(parents=[parent])],
                          ensure_ascii=False)
        for module, metered, executed in ((collection, first, source), (quant, second, outcome)):
            summary = _summary(module, metered, outcome=executed)
            self.assertTrue(summary["outcome_checked"])
            self.assertEqual(summary["new"]["total_tokens"], 28)
            for secret in (metered.review.request, metered.review.packet["prompt"], "invocation_id"):
                self.assertNotIn(secret, wire + json.dumps(summary, ensure_ascii=False))
            self.assertNotIn("total_tokens", wire)
        with self.assertRaises(ValueError):
            _summary(quant, second, outcome=source)
        with self.assertRaises(ValueError):
            _summary(quant, MeteredReview(second.review, first.usage), outcome=outcome)

    def test_changed_review_and_outcome_cannot_claim_usage(self):
        module, request, preview = _quant(depth=2)
        result = prepare_metered_review(module, request, StageProvider(), expected_preview=preview)
        stored = _roundtrip(asdict(result))
        review = stored["review"]
        restored = MeteredReview(ModuleReview(review["request"], review["packet"], review["expected_preview"]),
                                 stored["usage"])
        self.assertEqual(_summary(module, restored), _summary(module, result))
        for edit in (dict(expected_preview=None), dict(expected_preview=dict(preview, depth=4)),
                     dict(packet=dict(result.review.packet, prompt="changed")), dict(request="different")):
            with self.assertRaises(ValueError):
                _summary(module, replace(result, review=replace(result.review, **edit)))
