"""Keep each requested topic when a Korean list ends in a negated exclusion."""

from itertools import product
import unittest
from unittest.mock import Mock

from palamedes_planning_brief import preview_planning_prompt
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.expert_domains import BUILTIN_TECHNIQUES
from palamedes_sdk.expert_prompt import SelectionContext
from palamedes_sdk.expert_review import prepare_module_prompt, preview_module_prompt, verify_module_prompt
from palamedes_sdk.term_matching import select_techniques
from test_review_term_limit import CAPTURE, DOMAINS, GATE, TIME, NarrowingProvider, module, names


class ListScopeTests(unittest.TestCase):
    def test_contracted_opt_out_ends_review_without_suppressing_a_positive_request(self):
        for phrase, disabled in (
            ("전문용어는 쓰진 말고", True),
            ("전문 용어를 쓰지는 말고", True),
            ("전문용어는 넣지는 말고", True),
            ("전문용어를 이번엔 사용하진 말고", True),
            ("전문용어 추가를 하진 말고", True),
            ("전문 용어를 추가하지 않고", True),
            ("전문용어는 쓰지 않도록", True),
            ("전문 용어를 빼지 말고", False),
            ("전문용어 자동 적용은 끄진 말고", False),
            ("전문 용어를 추가하지 않으면 안 돼.", False),
        ):
            request = f"{phrase} 백테스트와 수집체계를 검토해"
            with self.subTest(request=request):
                expected = set() if disabled else {TIME, CAPTURE}
                self.assertEqual({r.term for r in select_techniques(request, BUILTIN_TECHNIQUES)}, expected)

    def test_keep_every_topic_when_a_user_negates_an_exclusion(self):
        for join, verb in product(("와 ", "랑 ", " 및 ", ", ", "·", " / "), (
            "제외하지 말고", "제외하지는 말고", "제외하진 말고", "제외는 하지 말고", "생략하지 않고",
            "일단 빼지 말고", "빼진 말고", "건너뛰지 말고", "둘 다 보류하지 말고", "미루지 말고",
            "중지하지 말고", "중단하지 않고", "누락하지 말고", "취소하지 말고", "미뤄 두지 말고",
        )):
            request = f"백테스트{join}수집체계를 {verb} 승인 조건도 검토해"
            with self.subTest(request=request):
                self.assertEqual({r.term for r in select_techniques(request, BUILTIN_TECHNIQUES)},
                                 {TIME, CAPTURE, GATE})

    def test_keep_actual_exclusions_separate_from_inclusion(self):
        for request, expected in (
            ("원본 수집과 백테스트는 제외하지 말고 승인 조건만 빼 줘", {TIME, CAPTURE}),
            ("백테스트와 원본 수집은 실행하지 말고 승인 조건을 검토해", {GATE}),
            ("백테스트와 원본 수집은 검토하지는 말고 승인 조건을 검토해", {GATE}),
            ("백테스트와 원본 수집은 취소하고 승인 조건은 취소하지 말고 검토해", {GATE}),
            ("백테스트와 원본 수집은 둘 다 빼고 승인 조건은 제외하지 말고 검토해", {GATE}),
            ("백테스트와 원본 수집을 뺀 뒤 승인 조건을 점검해", {GATE}),
            ("백테스트와 원본 수집을 뺀 다음에 승인 조건을 검토해", {GATE}),
            ("백테스트와 원본 수집은 아예 보류하고 승인 조건을 검토해", {GATE}),
            ("백테스트와 원본 수집은 이번엔 둘 다 제외하고 승인 조건을 검토해", {GATE}),
            ("백테스트와 원본 수집은 전부 이번에 생략하고 승인 조건을 검토해", {GATE}),
            ("백테스트와 원본 수집은 이번에 전부 제외하진 말고 검토해", {TIME, CAPTURE}),
            ("백테스트, 원본 수집, 승인 조건은 셋 다 일단 보류해", set()),
            ("백테스트 및 승인 조건은 보류하고 원본 수집은 생략하지 말고 검토해", {CAPTURE}),
            ("백테스트와 원본 수집은 건드리지 말고 승인 조건을 검토해", {GATE}),
            ("백테스트와 원본 수집은 생략하지 말고 검토해. 용어 보강은 하지 마", set()),
            ("Skip the backtest and source capture. Do not skip the decision gate.", {GATE}),
            ("Do not skip the backtest or source capture. Check the decision gate.", {TIME, CAPTURE, GATE}),
        ):
            with self.subTest(request=request):
                self.assertEqual({r.term for r in select_techniques(request, BUILTIN_TECHNIQUES)}, expected)

    def test_avoid_forwarding_scope_past_clauses_or_long_lists(self):
        for clause in ("실행하고", "진행하되", "진행한 다음", "실행한 뒤", "수행 후", "검토해. 대신",
                       "빼놓지 않고", "검토한 뒤", "점검해. " + "다음 " * 80):
            request = f"백테스트와 원본 수집을 {clause} 승인 조건은 제외해"
            with self.subTest(clause=clause):
                self.assertEqual({r.term for r in select_techniques(request, BUILTIN_TECHNIQUES)}, {TIME, CAPTURE})

    def test_planning_fields_and_later_constraints(self):
        mission = {"mission": "승인 조건과 백테스트를 빼지 말고 검토해",
                   "consequential_choice": "Select a date", "success_signal": "Reproducible decision"}
        for rules, expected in (
            ({}, {GATE, TIME}),
            ({"constraints": ["승인 조건과 백테스트는 생략하지 말고 검토해"]}, {GATE, TIME}),
            ({"constraints": ["승인 조건과 백테스트를 생략하지 말고 검토해", "백테스트 제외"]}, {GATE}),
            ({"non_goals": ["승인 조건"]}, {TIME}),
            ({"constraints": ["승인 조건과 백테스트는 이번에 보류해"]}, set()),
        ):
            with self.subTest(rules=rules):
                report = preview_planning_prompt(dict(mission, **rules), expert_depth=2, supporting_domains=DOMAINS)
                self.assertEqual({x["term"] for x in report["guidance"].get("techniques", [])}, expected)
                self.assertEqual(report["calls"]["minimum"], 6 if expected else 2)

    def test_mixed_scope_across_three_hosts(self):
        forbidden = Mock(side_effect=AssertionError("Unexpected host call"))
        for request in ("백테스트와 원본 수집, 승인 조건을 하나도 빼지 말고 검토해",
                        "원본 수집과 승인 조건 및 백테스트를 하나도 제외하지 말고 검토해"):
            for host, expected in ((quant_module(forbidden), TIME), (collection_module(forbidden), CAPTURE)):
                with self.subTest(request=request, host=host.domain):
                    preview = preview_module_prompt(host, request, depth=2, module_version=host.version)
                    self.assertEqual(names(preview["guidance"]), [expected])
                    self.assertEqual(preview["calls"]["minimum"], 4)
            planning = preview_planning_prompt({"mission": request}, expert_depth=2, expert_term_limit=2,
                                               max_calls=6, supporting_domains=DOMAINS)
            self.assertEqual(set(names(planning["guidance"])), {TIME, CAPTURE, GATE})
            self.assertEqual(planning["calls"]["minimum"], 7)
            self.assertFalse(planning["calls"]["can_start"])
        forbidden.assert_not_called()

    def test_changing_term_count_requires_a_new_preview_and_budget(self):
        request = "백테스트와 수집체계를 제외하지 말고 승인 조건도 점검해"
        host = module()
        options = dict(depth=2, term_limit=2)
        old = preview_module_prompt(host, request, selection=SelectionContext(non_goals=("백테스트",)), **options)
        draft = preview_module_prompt(host, request, **options)
        self.assertEqual(draft["review_stages"], ["D1", "D2", "D2b", "D5", "D6"])
        self.assertEqual((draft["calls"]["minimum"], draft["calls"]["with_repair"]), (5, 7))
        blocked = Mock(side_effect=AssertionError("Unexpected model call"))
        with self.assertRaisesRegex(ValueError, "expected preview"):
            prepare_module_prompt(host, request, blocked, expected_preview=old, **options)
        with self.assertRaisesRegex(ValueError, "budget"):
            prepare_module_prompt(host, request, blocked, max_calls=4, **options)
        blocked.assert_not_called()
        provider = NarrowingProvider(choice={"terms": [TIME, CAPTURE]})
        packet = prepare_module_prompt(host, request, provider, expected_preview=draft, **options)
        self.assertEqual(provider.calls, draft["review_stages"])
        self.assertTrue(all(item["original"] == request for item in provider.inputs))
        applied = verify_module_prompt(host, request, packet, expected_preview=draft)
        self.assertEqual(set(names(applied)), {TIME, CAPTURE})
