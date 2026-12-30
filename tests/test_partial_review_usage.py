"""Partial counts stay private, survive resume and never imply a completed total."""

from copy import deepcopy
from dataclasses import replace
import json
import unittest
from unittest.mock import Mock

from palamedes_observe import fingerprint
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.expert_review import prepare_module_prompt, preview_module_prompt
from palamedes_sdk.review_usage import ReviewResponse, prepare_metered_review, summarize_metered_review
from test_expert_review import StageProvider


def _review(module, request, reports, *, state=None, native=False):
    provider, saved = StageProvider(), []
    resume = state["checkpoint"] if state else None
    preview = preview_module_prompt(module, request, depth=2, resume=resume)
    usage = iter(reports)
    item = prepare_metered_review(
        module, request, lambda stage, data: ReviewResponse(provider(stage, data), next(usage)),
        expected_preview=preview, checkpoint=saved.append, resume=resume if native else state,
        expected_resume_id=fingerprint(state) if state and not native else None,
    )
    return item, saved


def _summary(module, item):
    return summarize_metered_review(module, item, expected_usage_id=fingerprint(item.usage))


class PartialReviewUsageTests(unittest.TestCase):
    def test_every_prefix_preserves_partial_counts(self):
        reports = [
            {"total_tokens": 7, "input_tokens": 2, "output_tokens": 3},
            {"prompt_tokens": 3, "cached_input_tokens": 2, "private-marker": 42},
            {"completion_tokens": 4}, {"cached_input_tokens": 2},
        ]
        for module, request in ((collection_module(None), "원본 행 검증"), (quant_module(None), "정정 전 수치")):
            item, saved = _review(module, request, reports)
            self.assertEqual(item.usage["contract"], "palamedes-review-usage/2")
            self.assertEqual([s["contract"].rsplit("/", 1)[1] for s in saved], ["1", "2", "2", "2"])
            plain = prepare_module_prompt(module, request, StageProvider(), depth=2)
            self.assertEqual(item.review.packet, plain)
            self.assertNotIn("private-marker", json.dumps([item.usage, saved, _summary(module, item)]))
            self.assertNotIn("input_tokens", json.dumps(plain))
            for count in range(5):
                with self.subTest(domain=module.domain, prefix=count):
                    state = json.loads(json.dumps(saved[count - 1])) if count else None
                    resumed, remaining = _review(module, request, reports[count:], state=state)
                    self.assertEqual(len(remaining), 4 - count)
                    self.assertEqual(resumed.usage["calls"][:count], item.usage["calls"][:count])
                    report = _summary(module, resumed)
                    self.assertEqual([c["total_tokens"] for c in report["calls"]], [7, None, None, None])
                    for key, group in (("new", range(count, 4)), ("reused", range(count))):
                        known = [n for i, n in enumerate([7, 3, 4]) if i in group]
                        self.assertEqual(report["token_bounds"][key], {
                            "lower_bound_tokens": sum(known) if known or not group else None,
                            "partial_calls": len(set(group) & {1, 2}), "missing_calls": int(3 in group),
                        })
                        if any(i > 0 for i in group):
                            self.assertIsNone(report[key]["total_tokens"])

    def test_zero_and_missing_remain_distinct(self):
        module, request = quant_module(None), "백테스트"
        result, _ = _review(module, request, [{"input_tokens": 0}, {"total_tokens": False}, None,
                                             {"output_tokens": -1}])
        report = _summary(module, result)
        self.assertEqual(report["token_bounds"]["new"], dict(lower_bound_tokens=0, partial_calls=1, missing_calls=3))
        self.assertIsNone(report["new"]["known_tokens"])
        self.assertIsNone(report["new"]["total_tokens"])

    def test_v1_and_native_checkpoints_stay_unmetered(self):
        module, request = collection_module(None), "수집체계"
        original, saved = _review(module, request, [None, None, {"total_tokens": 0}, {"cached_input_tokens": 2}])
        self.assertEqual(original.usage["contract"], "palamedes-review-usage/1")
        self.assertNotIn("token_bounds", _summary(module, original))
        for native in (False, True):
            item, _ = _review(module, request, [{"output_tokens": 9}, None], state=saved[1], native=native)
            self.assertEqual(item.usage["contract"], "palamedes-review-usage/2")
            self.assertEqual(_summary(module, item)["token_bounds"], {
                "new": dict(lower_bound_tokens=9, partial_calls=1, missing_calls=1),
                "reused": dict(lower_bound_tokens=None, partial_calls=0, missing_calls=2),
            })

    def test_partial_fields_require_matching_version(self):
        module, request = quant_module(None), "백테스트"
        result, checkpoints = _review(module, request, [{"output_tokens": 3}, None, None, None])
        saved = checkpoints[0]
        preview = preview_module_prompt(module, request, depth=2, resume=saved["checkpoint"])
        forbid = Mock(side_effect=AssertionError("Unexpected callback"))
        for change in ({"input_tokens": 1}, {"total_tokens": 2}, {"invocation_id": None}, {"extra": 1},
                       {"output_tokens": None}, {"output_tokens": -1}, {"output_tokens": True},
                       {"output_tokens": 1.5}, {"output_tokens": "3"}, {"completion_tokens": 3}, {}):
            with self.subTest(change=change):
                usage, state = deepcopy(result.usage), deepcopy(saved)
                for obj in (usage, state):
                    if change:
                        obj["calls"][0].update(change)
                    else:
                        obj["contract"] = obj["contract"].split("/")[0] + "/1"
                with self.assertRaises(ValueError):
                    _summary(module, replace(result, usage=usage))
                with self.assertRaises(ValueError):
                    prepare_metered_review(module, request, forbid, expected_preview=preview, resume=state,
                                            expected_resume_id=fingerprint(state), checkpoint=forbid)
        changed = deepcopy(saved)
        changed["calls"][0]["output_tokens"] = 8
        with self.assertRaises(ValueError):
            prepare_metered_review(module, request, forbid, expected_preview=preview, resume=changed,
                                    expected_resume_id=fingerprint(saved), checkpoint=forbid)
        forbid.assert_not_called()
