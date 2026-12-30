"""Scope changes must agree across planning, collection, Quant and offline replay."""

from copy import deepcopy
import unittest
from unittest.mock import Mock, patch

from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, preview_planning_prompt, verify_planning_generation
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.expert_domains import BUILTIN_TECHNIQUES
from palamedes_sdk.expert_review import prepare_module_prompt, preview_module_prompt, verify_module_prompt
from palamedes_sdk.term_matching import select_techniques
from test_expert_prompt import RecordingProvider
from test_expert_review import StageProvider
from test_mission_selection import selected_mission
from test_prompt_preview import Planner


DOMAINS = ("quant", "collection")


class RequestScopeTests(unittest.TestCase):
    def test_no_extra_review_even_with_prior_mission_fields(self):
        for request in (
            "전문 용어 추가를 하지 말고 백테스트를 검토해", "전문용어 자동 적용은 꺼 줘. 원본 수집을 개선해",
            "전문 용어 없이 백테스트를 검토해", "전문 용어를 사용하지 말고 가설을 검토해",
            "용어 보강 기능을 꺼 줘. 승인 조건을 분석해", "Please turn off prompt enrichment for the backtest.",
            "전문 용어는 넣지 말고 가설 검증 계획을 세워 줘", "백테스트 검토를 중지해", "일단 멈춰. 백테스트는 나중에 하자",
            "백테스트 검토는 여기서 그만하고 데이터 계보를 확인해",
            "백테스트란 무엇인가요?", "데이터 계보의 정의만 설명해 주세요", "What is a backtest?",
            "I only need the definition of source capture.", "Please cancel this review of the backtest.",
            "Please stop.", "Stop reviewing source capture.", "Do not enrich the prompt. Analyze data lineage.",
            "Don’t add technical terms. Review the backtest.",
            "전문용어는 일단 쓰지 말고 수집 체계를 점검해",
            "전문 용어 자동 적용을 잠시 꺼 줘. 원본수집을 검증해",
            "전문 용어는 이번엔 자동 적용하지 마. 수집체계를 검증해",
            "전문 용어는 이번에 빼 주세요. 승인 조건을 검토해",
            "Do not use any technical terms. Verify the backtest.",
            "Do not enrich my prompt. Review the decision gate.",
            "Review the data lineage without adding any technical terminology.",
        ):
            with self.subTest(request=request):
                mission = selected_mission(mission=request)
                original = deepcopy(mission)
                options = dict(expert_depth=4, expert_term_limit=1, expert_full=True, expert_diagnostic=True,
                               supporting_domains=DOMAINS, planning_stage="direction", max_calls=2)
                preview = preview_planning_prompt(mission, **options)
                self.assertEqual(preview["calls"]["with_repair"], 2)
                self.assertEqual(preview["guidance"], {})
                provider, receipts = RecordingProvider([]), []
                result = generate_planning_brief(mission, provider, record=receipts.append, **options)
                self.assertEqual(provider.calls, 2)
                self.assertEqual(mission, original)
                self.assertEqual([input_["mission"] for input_ in provider.inputs], [original, original])
                receipt, = receipts
                self.assertEqual(receipt["terms"], [])
                self.assertNotIn("expert_prompt", result)
                status = verify_planning_generation(result, receipt, fingerprint(receipt), mission_record=mission)
                self.assertFalse(status["execution_authority_issued"])

    def test_omitted_work_cannot_consume_a_shortlist_slot(self):
        for request, expected in (
            ("백테스트와 수집 이력은 이번엔 생략하고 승인 조건을 검토해", "Decision Gate"),
            ("백테스트 검토는 여기서 그만하고 데이터 계보를 검증해", "Data Lineage"),
            ("가설 검토를 멈추고 원본 수집을 설계해", "Source Capture"),
            ("기존 수집 이력은 안 건드리고 승인 조건만 검토해", "Decision Gate"),
            ("가설의 의미만 알려주고 원본 수집을 개선해", "Source Capture"),
            ("Don’t change the backtest. Review the source capture.", "Source Capture"),
            ("Please show me the backtest and analyze data lineage.", "Data Lineage"),
            ("Explain the term Brier Score and review source capture.", "Source Capture"),
            ("Review the backtest without modifying the existing source capture.", "Point-in-Time Analysis"),
            ("Stop reviewing the backtest and check source capture.", "Source Capture"),
            ("Never change or run source capture. Review the backtest.", "Point-in-Time Analysis"),
            ("백테스트는 이번에 하지 말고 수집체계만 검증해", "Source Capture"),
            ("백테스트는 일단 하지 마. 원본 수집을 검증해", "Source Capture"),
            ("데이터 계보와 수집 이력은 일단 빼 줘. 백테스트를 검토해", "Point-in-Time Analysis"),
            ("원본 수집은 이번만 빼 주세요. 승인 조건을 검토해", "Decision Gate"),
            ("Leave the backtest alone and review the decision gate.", "Decision Gate"),
        ):
            with self.subTest(request=request):
                mission = {"mission": request}
                options = dict(expert_depth=4, expert_term_limit=1, max_calls=8, planning_stage="direction",
                               supporting_domains=DOMAINS)
                preview = preview_planning_prompt(mission, **options)
                self.assertEqual(preview["calls"]["minimum"], 8)
                self.assertNotIn("D2b", preview["review_stages"])
                provider, receipts = Planner(), []
                result = generate_planning_brief(mission, provider, record=receipts.append, **options)
                receipt, = receipts
                self.assertEqual(receipt["terms"], [expected])
                self.assertEqual(provider.stages.calls, preview["review_stages"])
                self.assertEqual(receipt["guidance_id"], preview["guidance_id"])
                status = verify_planning_generation(result, receipt, fingerprint(receipt), mission_record=mission)
                self.assertEqual(status["call_count"], 8)

    def test_conditional_stops_and_double_negatives_keep_requested_work(self):
        for request in (
            "백테스트를 생략하지 말고 검토해", "백테스트 중단 문제를 진단해", "백테스트가 실패하면 중지해",
            "백테스트를 점검한 뒤 중단해", "Please stop the backtest when the job fails.",
            "전문 용어 적용을 끄지 말고 백테스트를 검토해", "백테스트를 개선해. 용어 보강을 비활성화하지 마",
            "Don't turn off expert terminology. Review the backtest.",
            "Stop here if the backtest fails.", "Stop loss rules for the backtest need review.",
            "Do not skip expert terminology for the backtest.", "Don’t stop reviewing the backtest.",
            "What is wrong with the backtest?", "Keep reviewing the backtest.",
            "전문 용어 자동 적용을 잠시 끄지 말고 백테스트를 검토해",
            "전문 용어 보강은 이번에 꺼 두지 말고 백테스트를 검증해",
            "백테스트는 일단 빼지 말고 검토해", "백테스트를 이번에 생략하지 말고 검증해",
            "Review the backtest alone.", "Don’t leave the backtest alone.", "Leave the backtest running.",
            "Leave the backtest alone if the job fails.",
        ):
            with self.subTest(request=request):
                rows = select_techniques(request, BUILTIN_TECHNIQUES)
                self.assertEqual([row.term for row in rows], ["Point-in-Time Analysis"])

    def test_different_modules_observe_the_same_opt_out(self):
        forbidden = Mock(side_effect=AssertionError("Unexpected callback"))
        for host, request in (
            (collection_module(forbidden), "원본 수집에 대한 검토를 중단하고 백테스트를 개선해"),
            (quant_module(forbidden), "Stop reviewing the backtest and check data lineage."),
            (quant_module(forbidden), "전문 용어 추가는 하지 마. 백테스트를 검토해"),
            (collection_module(forbidden), "Don't add technical terms. Analyze data lineage."),
            (collection_module(forbidden), "원본 수집은 일단 빼 줘. 기능을 구현해"),
            (quant_module(forbidden), "백테스트는 이번에 하지 말고 수집체계만 검증해"),
            (quant_module(forbidden), "Leave the backtest alone and review the decision gate."),
        ):
            with self.subTest(request=request):
                preview = preview_module_prompt(host, request, depth=4, full=True, max_calls=0)
                self.assertEqual(preview["calls"]["with_repair"], 0)
                self.assertIsNone(prepare_module_prompt(host, request, forbidden, depth=4, full=True, max_calls=0))
        forbidden.assert_not_called()

    def test_constraints_override_positive_fields_without_changing_the_original(self):
        for rule in ("승인 조건과 가설은 일단 보류해", "Don’t change the decision gate or the hypothesis.",
                     "승인 조건과 가설은 이번에 하지 마", "Do not use any expert terminology."):
            mission = selected_mission(mission="가설과 의사결정을 검토해", constraints=[rule])
            original = deepcopy(mission)
            self.assertEqual(preview_planning_prompt(mission, expert_depth=4)["guidance"], {})
            self.assertEqual(original, mission)

    def test_saved_field_advice_must_still_apply_to_the_mission(self):
        mission = selected_mission(mission="Please stop reviewing the backtest.")
        records = []
        # Reproduce a previous selector which recommended a gate despite the stop.
        gate, = (item for item in BUILTIN_TECHNIQUES if item.term == "Decision Gate")
        with patch("palamedes_sdk.expert_prompt.select_techniques", return_value=[gate]):
            result = generate_planning_brief(mission, RecordingProvider([]), planning_stage="direction",
                                             record=records.append)
        receipt, = records
        original = deepcopy((result, receipt))
        report = verify_planning_generation(result, receipt, fingerprint(receipt))
        self.assertFalse(report["inputs_checked"])
        with self.assertRaisesRegex(ValueError, "source fields.*prompt-preview"):
            verify_planning_generation(result, receipt, fingerprint(receipt), mission_record=mission)
        self.assertEqual(original, (result, receipt))
        self.assertEqual(preview_planning_prompt(mission, expert_depth=4)["guidance"], {})

    def test_revised_request_cannot_reuse_the_old_review(self):
        forbidden = Mock(side_effect=AssertionError("Unexpected callback"))
        module = quant_module(forbidden)
        checkpoints = []
        packet = prepare_module_prompt(module, "Review the backtest.", StageProvider(), depth=2,
                                       checkpoint=checkpoints.append)
        updated = "Stop reviewing the backtest."
        with self.assertRaises(ValueError):
            verify_module_prompt(module, updated, packet)
        with self.assertRaises(ValueError):
            prepare_module_prompt(module, updated, forbidden, depth=2, resume=checkpoints[-1])
        forbidden.assert_not_called()
