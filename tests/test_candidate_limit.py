"""Separate the number of local matches from the review's final selection."""

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from palamedes import build_parser
from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, preview_planning_prompt, verify_planning_generation
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.expert_prompt import SelectionContext
from palamedes_sdk.expert_review import prepare_module_prompt, preview_module_prompt, verify_module_prompt
from palamedes_sdk.modules import run_module
from palamedes_sdk.term_matching import select_techniques
from test_quant_handoff import cli
from test_review_term_limit import DOMAINS, NarrowingProvider, module, names


REQUEST = "모듈 간 연동과 승인 조건, 기준 시각 이후의 정정, 십진수 비교, 저장소 대조와 원본 무결성을 검증해"
QUANT = "백테스트와 시계열 교차 검증, 확률 예측과 수치 정밀도 오류를 검토해"
COLLECTION = "원본 수집, 저장소 대조, 파일 무결성, 중복 수집과 데이터 계보를 검증해"


class CandidateLimitTests(unittest.TestCase):
    def test_expansion_preserves_the_default_prefix_and_never_fills_unused_slots(self):
        mission = {"mission": REQUEST}
        options = dict(supporting_domains=DOMAINS, expert_depth=2, expert_term_limit=3)
        default = preview_planning_prompt(mission, **options)
        self.assertEqual(default, preview_planning_prompt(mission, expert_candidate_limit=3, **options))
        self.assertNotIn("candidate_limit", default)
        self.assertNotIn("candidate_limit", default["guidance"])
        wide = preview_planning_prompt(mission, expert_candidate_limit=10, **options)
        eligible = wide["guidance"]["techniques"]
        self.assertEqual(len(eligible), 6)
        self.assertEqual(eligible[:3], default["guidance"]["techniques"])
        self.assertEqual({item["domain"] for item in eligible[:3]}, {"planning", *DOMAINS})
        for limit in range(1, 8):
            preview = preview_planning_prompt(mission, expert_candidate_limit=limit, **options)
            self.assertEqual(preview["guidance"]["techniques"], eligible[:limit])
            self.assertEqual("D2b" in preview["review_stages"], limit > 3)
            self.assertEqual(preview["calls"]["minimum"], 6 + int(limit > 3))
        self.assertEqual(set(names(preview_planning_prompt(mission, expert_candidate_limit=10)["guidance"])),
                         {"Interface Contract", "Decision Gate"})
        for text in ("중지해. " + REQUEST, REQUEST + " 용어 보강 없이", "안녕하세요"):
            self.assertFalse(preview_planning_prompt({"mission": text}, expert_candidate_limit=9, **options)["guidance"])
        self.assertFalse(preview_planning_prompt(mission, expert_candidate_limit=9, expert_depth=0)["guidance"])

    def test_mission_exclusions_and_structured_attribution_survive_wider_selection(self):
        mission = dict(mission=REQUEST, non_goals=["원본 무결성"], constraints=["저장소 대조는 제외해"],
                       next_probe="Check the original.", falsifiers=["The claim changes."])
        terms = preview_planning_prompt(mission, expert_candidate_limit=12, supporting_domains=DOMAINS)["guidance"]
        self.assertEqual(set(names(terms)), {"Point-in-Time Analysis", "Interface Contract", "Decimal Arithmetic",
                                            "Decision Gate", "Validation Probe"})
        probe, = [item for item in terms["techniques"] if item["term"] == "Validation Probe"]
        self.assertEqual(probe["source_fields"], ["next_probe", "falsifiers"])

    def test_selection_can_retain_terms_beyond_the_default_three_and_replay_them(self):
        chosen = ["Decimal Arithmetic", "Storage Reconciliation", "Decision Gate"]
        provider = NarrowingProvider(choice={"terms": list(reversed(chosen))})
        opts = dict(supporting_domains=DOMAINS, expert_candidate_limit=6, expert_term_limit=3,
                    planning_stage="direction", expert_depth=2, max_calls=7)
        mission = {"mission": REQUEST}
        receipt, states = [], []
        plan = generate_planning_brief(mission, provider, record=receipt.append, review_checkpoint=states.append, **opts)
        self.assertEqual(provider.calls, ["D1", "D2", "D2b", "D5", "D6"])
        self.assertEqual(len(provider.inputs[2]["meanings"]), 6)
        for payload in provider.inputs[3:]:
            self.assertEqual(set(payload["meanings"]), set(chosen))
        for payload in provider.plans:
            self.assertEqual(names(payload["expert_prompt"]), chosen)
        report = verify_planning_generation(plan, receipt[0], fingerprint(receipt[0]), mission_record=mission,
                                             include_review_summary=True)
        self.assertTrue(report["inputs_checked"])
        self.assertEqual(report["review_summary"]["selected_terms"], chosen)
        self.assertEqual(report["review_summary"]["omitted_terms"], receipt[0]["terms"][:3])
        replay = NarrowingProvider()
        first = preview_planning_prompt(mission, resume_review=states[-1], provider=replay, **opts)
        self.assertEqual(first["review_resume"]["minimum_new_calls"], 2)
        # Both limits retrieve the same six terms. The review still belongs to the original configuration.
        for changed in (dict(expert_candidate_limit=7), dict(expert_term_limit=2)):
            with self.assertRaises(ValueError):
                generate_planning_brief(mission, replay, resume_review=states[-1], **dict(opts, **changed))
        self.assertFalse(replay.calls or replay.plans)

    def test_module_hosts_reject_changed_limits_before_execution(self):
        selection = SelectionContext(candidate_limit=6)
        provider = NarrowingProvider(choice={"terms": ["Decision Gate"]})
        target = module()
        packet = prepare_module_prompt(target, REQUEST, provider, depth=2, term_limit=1, selection=selection)
        outcome = run_module(target, REQUEST, {}, prepared_prompt=packet, selection=selection, record=lambda _: None)
        self.assertEqual(len(outcome.receipt["terms"]), 6)
        self.assertEqual(names(outcome.output["applied"]), ["Decision Gate"])
        verify_module_prompt(target, REQUEST, packet, selection=selection, outcome=outcome)
        execute = Mock(side_effect=AssertionError("Unexpected execution"))
        for changed in (SelectionContext(), replace(selection, candidate_limit=7)):
            with self.assertRaises(ValueError):
                run_module(replace(target, execute=execute), REQUEST, {}, prepared_prompt=packet, selection=changed,
                           record=lambda _: None)
        # Equal Python values can have distinct JSON types. Only the exact guidance is eligible.
        for limit, alias in ((1, True), (6, 6.0)):
            scope = SelectionContext(candidate_limit=limit)
            altered = prepare_module_prompt(target, REQUEST, NarrowingProvider(), depth=2, selection=scope)
            altered["guidance"]["candidate_limit"] = alias
            with self.assertRaises(ValueError):
                run_module(replace(target, execute=execute), REQUEST, {}, prepared_prompt=altered, selection=scope,
                           record=lambda _: None)
        execute.assert_not_called()

    def test_collection_and_quant_candidates_match_the_cli(self):
        forbidden = Mock(side_effect=AssertionError("Unexpected adapter call"))
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "request"
            for target, request, size, choice in ((collection_module(forbidden), COLLECTION, 5, "Deduplication"),
                                                  (quant_module(forbidden), QUANT, 4, "Point-in-Time Analysis")):
                source.write_text(request, encoding="utf-8")
                options = dict(depth=3, selection=SelectionContext(candidate_limit=6), term_limit=2)
                report = preview_module_prompt(target, request, **options)
                self.assertEqual(cli(tmp, "prompt-preview", "--module", target.domain, "--request-file", source,
                                     "--expert-depth", "3", "--expert-candidate-limit", "6",
                                     "--expert-term-limit", "2"), report)
                self.assertEqual(len(names(report["guidance"])), size)
                provider = NarrowingProvider(choice={"terms": [choice]})
                packet = prepare_module_prompt(target, request, provider, **options)
                final = verify_module_prompt(target, request, packet, selection=options["selection"])
                self.assertEqual(names(final), [choice])
        forbidden.assert_not_called()

    def test_invalid_or_inconsistent_limits_never_reach_the_provider(self):
        mission = {"mission": REQUEST}
        provider = NarrowingProvider()
        for limit in (True, False, None, 1.5, "6", 0, -1):
            with self.subTest(limit=limit):
                with self.assertRaises(ValueError):
                    select_techniques("", [], candidate_limit=limit)
                with self.assertRaises(ValueError):
                    preview_planning_prompt(mission, expert_candidate_limit=limit)
                with self.assertRaises(ValueError):
                    generate_planning_brief(mission, provider, expert_candidate_limit=limit)
        self.assertFalse(provider.calls or provider.plans)
        records = []
        result = generate_planning_brief(mission, provider, expert_candidate_limit=6, supporting_domains=DOMAINS,
                                         planning_stage="direction", record=records.append)
        for altered in (False, 0, 5, 6.0, None):
            saved = deepcopy(result)
            if altered is None:
                del saved["expert_prompt"]["candidate_limit"]
            else:
                saved["expert_prompt"]["candidate_limit"] = altered
            receipt = dict(records[0], output_id=fingerprint(saved), guidance_id=fingerprint(saved["expert_prompt"]))
            with self.assertRaisesRegex(ValueError, "candidate limit"):
                verify_planning_generation(saved, receipt, fingerprint(receipt), mission_record=mission)

    def test_expected_preview_guards_the_candidate_limit_before_provider_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            mission, preview, output = (Path(tmp) / name for name in ("mission", "preview", "output"))
            mission.write_text(json.dumps({"mission": REQUEST}), encoding="utf-8")
            args = ("--mission", mission, "--expert-domain", "collection", "--expert-domain", "quant")
            report = cli(tmp, "prompt-preview", *args, "--expert-candidate-limit", "6", "--bind-inputs")
            preview.write_text(json.dumps(report), encoding="utf-8")
            parser = build_parser()
            with patch("palamedes_planning_brief.provider_from_config") as create:
                for limit in ("0", "3", "7"):
                    options = (*args, "--output", output, "--expert-candidate-limit", limit, "--expect-preview", preview)
                    parsed = parser.parse_args(["planning-brief", *map(str, options)])
                    with self.assertRaises(ValueError):
                        parsed.func(parsed)
                create.assert_not_called()
            self.assertFalse(output.exists())
