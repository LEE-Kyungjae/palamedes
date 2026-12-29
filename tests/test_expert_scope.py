"""Check exclusions at the selection, budgeting, review and receipt boundaries."""

import itertools
import unittest
from copy import deepcopy
from unittest.mock import Mock

from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, preview_planning_prompt, verify_planning_generation
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.expert_domains import COLLECTION, PLANNING, QUANT
from palamedes_sdk.expert_prompt import Technique, expert_prompt
from palamedes_sdk.expert_review import prepare_module_prompt, preview_module_prompt, verify_module_prompt
from palamedes_sdk.modules import Module, run_module
from test_expert_review import StageProvider
from test_prompt_preview import Planner


DOMAINS = ("quant", "collection")
ROWS = PLANNING + QUANT + COLLECTION


def terms(prompt):
    return [item["term"] for item in prompt.get("techniques", [])]


class ExpertScopeTests(unittest.TestCase):
    def test_excluded_names_do_not_reactivate_their_shorter_cues(self):
        for cues in ("hdri|sky", "sky|hdri", "hdrisky|hdri|sky", "sky|hdri sky|hdri"):
            technique = Technique("graphics", "HDRI Sky", cues, "sample", "compare", "manual")
            for request in ("HDRI Sky는 제외해", "A와 HDRI Sky 제외", "Preserve the HDRI Sky.",
                            "ＨＤＲＩ　ＳＫＹ는 빼고", "HDRISky는 그대로"):
                with self.subTest(cues=cues, request=request):
                    self.assertEqual(expert_prompt(request, "graphics", (technique,)), {})
            for request in ("Keep the HDRI Sky. Improve the sky.", "HDRI Sky는 그대로 두고 HDRI 검토"):
                self.assertEqual(terms(expert_prompt(request, "graphics", (technique,))), ["HDRI Sky"])

    def test_grouped_exclusions_in_either_language_keep_the_other_action(self):
        for group in itertools.permutations(("백테스트", "원본 수집", "가설")):
            for connector in ("와 ", "하고 ", " 및 ", ", ", "·", "/", "、"):
                request = connector.join(group) + "은 모두 제외하고 승인 조건을 검토해"
                with self.subTest(request=request):
                    advice = expert_prompt(request, "planning", iter(ROWS), supporting_domains=DOMAINS)
                    self.assertEqual(terms(advice), ["Decision Gate"])
        for one, two, three in itertools.permutations(("backtest", "source capture", "hypothesis")):
            request = f"Preserve the {one}, {two}, and the current {three}. Review dependencies."
            with self.subTest(request=request):
                advice = expert_prompt(request, "planning", ROWS, supporting_domains=DOMAINS)
                self.assertEqual(terms(advice), ["Dependency Mapping"])

    def test_lists_do_not_require_a_neighboring_domain_or_trigger_the_host(self):
        forbidden = Mock(side_effect=AssertionError("Unexpected callback"))
        for module, request in (
            (quant_module(forbidden), "백테스트와 데이터 수집은 제외하고 승인 조건 검토"),
            (collection_module(forbidden), "Keep the hypothesis and source capture. Verify the backtest."),
            (quant_module(forbidden), "Show the backtest and analyze dependencies."),
            (collection_module(forbidden), "데이터 수집은 보여주고 승인 조건을 검토해"),
        ):
            with self.subTest(request=request):
                budget = preview_module_prompt(module, request, depth=4, max_calls=0)
                self.assertEqual(budget["guidance"], {})
                self.assertEqual(budget["calls"]["with_repair"], 0)
                self.assertIsNone(prepare_module_prompt(module, request, forbidden, depth=4, max_calls=0))
        forbidden.assert_not_called()

    def test_ordinary_sentences_and_explicit_changes_end_exclusion_scope(self):
        for request, expected in (
            ("기존 가설은 유지하고 새 가설을 검증해", {"Validation Probe"}),
            ("가설을 검증하고 데이터 수집은 제외해", {"Validation Probe"}),
            ("가설과 데이터 수집을 검증하고 재처리는 제외해", {"Validation Probe", "Source Capture"}),
            ("가설과 데이터 수집 검토 후 승인 조건은 그대로", {"Validation Probe", "Source Capture"}),
            ("Keep the hypothesis and verify the backtest and dependencies.",
             {"Point-in-Time Analysis", "Dependency Mapping"}),
            ("Skip the hypothesis. Review source capture and the backtest.",
             {"Source Capture", "Point-in-Time Analysis"}),
            ("Keep the backtest and skip the hypothesis, then improve data lineage.", {"Data Lineage"}),
            ("Stop condition for the backtest", {"Point-in-Time Analysis", "Decision Gate"}),
            ("가설과 중단 조건을 검토하고 결과를 보여줘", {"Validation Probe", "Decision Gate"}),
            ("승인 조건 정의", {"Decision Gate"}),
            ("Define the decision gate for the rollout", {"Decision Gate"}),
            ("What is wrong with the backtest?", {"Point-in-Time Analysis"}),
            ("백테스트 실패 원인이 뭐야?", {"Point-in-Time Analysis"}),
            ("가설이 뭐야? 백테스트를 검토해", {"Point-in-Time Analysis"}),
            ("가설은 제외하지 말고 검토해", {"Validation Probe"}),
            ("Do not exclude the hypothesis.", {"Validation Probe"}),
            ("백테스트는 유지보수하고 가설은 제외해", {"Point-in-Time Analysis"}),
            ("Do not review the hypothesis or change data lineage. Verify the backtest.",
             {"Point-in-Time Analysis"}),
        ):
            with self.subTest(request=request):
                selected = expert_prompt(request, "planning", ROWS, supporting_domains=DOMAINS)
                self.assertEqual(set(terms(selected)), expected)

    def test_preservation_and_definition_requests_only_pay_for_planning(self):
        for request in (
            "백테스트·데이터 수집은 유지해", "가설과 승인 조건은 건드리지 마",
            "데이터 수집하고 백테스트는 둘 다 제외해", "백테스트와 데이터 수집을 빼 줘",
            "What is a hypothesis?", "가설이란 무엇인가요?", "가설과 승인 조건은 보여주기만 해",
            "Keep the backtest or the hypothesis.", "Skip the hypothesis, backtest and dependencies.",
            "승인 조건과 가설을 검토해. 원문 그대로 전달만 해줘", "백테스트가 뭐야?", "가설 뜻만 알려줘",
            "Explain the term hypothesis", "What does backtest mean?",
            "백테스트를 검토해. 전문 용어 추가하지 마", "Review the hypothesis without adding expert terms.",
        ):
            with self.subTest(request=request):
                mission = {"mission": request}
                config = dict(expert_depth=4, max_calls=2, supporting_domains=DOMAINS)
                preview = preview_planning_prompt(mission, **config)
                self.assertEqual(preview["calls"]["with_repair"], 2)
                self.assertEqual(preview["review_stages"], [])
                provider, receipts = Planner(), []
                generated = generate_planning_brief(mission, provider, planning_stage="direction",
                                                     record=receipts.append, **config)
                receipt, = receipts
                self.assertEqual(provider.stages.calls, [])
                self.assertEqual(receipt["terms"], [])
                self.assertEqual(provider.planning_calls, 2)
                self.assertNotIn("expert_prompt", generated)
                result = verify_planning_generation(generated, receipt, fingerprint(receipt), mission_record=mission)
                self.assertFalse(result["execution_authority_issued"])

    def test_constraints_can_veto_both_field_selection_and_other_aliases(self):
        for rule, expected in (
            ("승인 조건과 가설은 수정하지 마", []),
            ("Do not change the decision gate or the hypothesis.", []),
            ("의사결정은 제외 (Decision Gate)", ["Validation Probe"]),
            ("Decision Gate 관련 승인 조건 제외", ["Validation Probe"]),
        ):
            with self.subTest(rule=rule):
                mission = dict(mission="Choose a pilot", hypotheses=["unknown"], next_probe="compare",
                               success_signal="goal", consequential_choice="options", constraints=[rule])
                before = deepcopy(mission)
                preview = preview_planning_prompt(mission, expert_depth=2)
                self.assertEqual(terms(preview["guidance"]), expected)
                cap = preview["calls"]["minimum"]
                provider, receipts = Planner(), []
                generated = generate_planning_brief(mission, provider, planning_stage="direction", expert_depth=2,
                                                     max_calls=cap, record=receipts.append)
                self.assertEqual(mission, before)
                self.assertEqual(receipts[0]["terms"], expected)
                self.assertEqual(generated["call_count"], cap)
                verify_planning_generation(generated, receipts[0], fingerprint(receipts[0]), mission_record=mission)

    def test_review_keeps_only_requested_custom_terms_through_replay_and_execution(self):
        rows = tuple(Technique("custom", term, cue, "apply", "verify", "manual")
                     for term, cue in (("Sampling", "표본"), ("Trace", "경로"), ("Coverage", "범위")))
        module = Module("custom", "1", rows, lambda _, advice: {"terms": terms(advice)}, lambda *_: ("source",))
        request = "표본과 경로는 유지하고 범위를 검토해"
        preview = preview_module_prompt(module, request, depth=3)
        self.assertEqual(terms(preview["guidance"]), ["Coverage"])
        provider, checkpoints = StageProvider(), []
        packet = prepare_module_prompt(module, request, provider, depth=3, max_calls=5, checkpoint=checkpoints.append)
        self.assertEqual(provider.calls, preview["review_stages"])
        self.assertTrue(all(p["original"] == request for p in provider.inputs))
        replay = prepare_module_prompt(module, request, self.fail, depth=3, max_calls=5, resume=checkpoints[-1])
        self.assertEqual(replay, packet)
        result = run_module(module, request, {}, record=lambda _: None, prepared_prompt=replay)
        self.assertEqual(result.output["terms"], ["Coverage"])
        verify_module_prompt(module, request, packet, outcome=result)
        with self.assertRaisesRegex(ValueError, "does not match"):
            verify_module_prompt(module, "표본과 경로도 검토해", packet)
