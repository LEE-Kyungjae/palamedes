"""A task deferred by its host should not spend a term or a review call."""

import unittest
from unittest.mock import Mock

from palamedes_planning_brief import preview_planning_prompt
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.expert_domains import BUILTIN_TECHNIQUES
from palamedes_sdk.expert_review import prepare_module_prompt, preview_module_prompt
from palamedes_sdk.term_matching import select_techniques
from test_mission_selection import selected_mission


class DeferredTechniqueTests(unittest.TestCase):
    def test_deferred_items_stay_out_of_the_shortlist(self):
        for text, term in (
            ("기획 인용 대조는 나중에 하고 원본 행을 검증해", "Row-Level Validation"),
            ("정정 전 수치 검토는 추후로 미루고 인용문을 대조해", "Citation Verification"),
            ("백테스트와 원본 행 검증은 다음에 하자. 승인 조건을 검토해", "Decision Gate"),
            ("원본 행 검증은 뒤로 미뤄 줘. 최초 발표치를 비교해", "Data Vintage"),
            ("Defer the backtest and verify citations.", "Citation Verification"),
            ("Postpone checking data vintages and source capture. Review the decision gate.", "Decision Gate"),
            ("Defer the backtest and calculate the Brier score.", "Brier Score"),
            ("Defer the backtest until tomorrow. Check the source and target rows.", "Row-Level Validation"),
            ("Check the citations. Postpone the backtest.", "Citation Verification"),
            ("Defer the backtest. Review the backtest instead.", "Point-in-Time Analysis"),
        ):
            with self.subTest(text=text):
                preview = preview_planning_prompt(
                    {"mission": text}, supporting_domains=("quant", "collection"),
                    expert_depth=2, expert_term_limit=1, max_calls=6,
                )
                self.assertEqual([t["term"] for t in preview["guidance"]["techniques"]], [term])
                self.assertEqual(preview["review_stages"], ["D1", "D2", "D5", "D6"])
                self.assertTrue(preview["calls"]["can_start"])

    def test_deferred_requests_do_not_inherit_mission_fields(self):
        for text in ("인용문 검증은 나중에 하자", "백테스트는 다음에 검토하자", "원본 행 대조를 미뤄 줘",
                     "백테스트는 나중에", "백테스트는 다음에 검토해줘", "백테스트를 미뤄주세요",
                     "나중에 백테스트를 하자", "Run the backtest later.",
                     "Postpone the backtest.", "Please defer reviewing the data vintage.",
                     "Postpone checking the backtest until tomorrow."):
            with self.subTest(text=text):
                preview = preview_planning_prompt(selected_mission(mission=text),
                                                  supporting_domains=("quant", "collection"),
                                                  expert_depth=4, expert_full=True, max_calls=2)
                self.assertFalse(preview["guidance"])
                self.assertEqual(preview["calls"]["with_repair"], 2)

    def test_deadlines_and_negated_deferrals_keep_the_work_in_scope(self):
        for text in (
            "백테스트는 나중에 하지 말고 지금 해", "백테스트를 미루지 마", "백테스트를 다음에 할 수 있게 설계해",
            "백테스트를 추후로 미뤄 두지 마",
            "백테스트를 마친 다음에 배포해", "백테스트가 실패하면 다음에 하자",
            "Don't defer the backtest.", "Do not postpone checking the backtest.",
            "Never defer the backtest.", "Defer the backtest if data is missing.",
            "Run the backtest now, not later.", "Review the backtest and report the results later.",
            "Review the backtest and postpone the release.", "백테스트를 분석하고 나중에 배포해",
        ):
            with self.subTest(text=text):
                rows = select_techniques(text, BUILTIN_TECHNIQUES)
                self.assertEqual([row.term for row in rows], ["Point-in-Time Analysis"])

    def test_constraints_exclude_only_deferred_groups(self):
        for condition in ("승인 조건과 가설은 추후로 미뤄", "Defer the decision gate and the hypothesis."):
            mission = selected_mission(mission="승인 조건과 가설, 정정 전 수치를 검토해", constraints=[condition])
            preview = preview_planning_prompt(mission, supporting_domains=("quant",))
            self.assertEqual([t["term"] for t in preview["guidance"]["techniques"]], ["Data Vintage"])

    def test_deferred_hosts_do_not_spend_review_calls(self):
        forbidden = Mock(side_effect=AssertionError("unexpected callback"))
        for module, text in (
            (collection_module(forbidden), "원본 행 검증은 나중에 하고 정정 전 수치를 비교해"),
            (quant_module(forbidden), "Postpone reviewing the data vintages and check source capture."),
        ):
            options = dict(depth=4, max_calls=0, full=True)
            preview = preview_module_prompt(module, text, **options)
            self.assertEqual(preview["calls"]["with_repair"], 0)
            packet = prepare_module_prompt(module, text, forbidden, expected_preview=preview, **options)
            self.assertIsNone(packet)
        forbidden.assert_not_called()
