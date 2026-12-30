"""Check domain-owned instructions through selection, budgeting and a verified replay."""

from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, preview_planning_prompt, verify_planning_generation
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.expert_catalog import read_catalogs
from palamedes_sdk.expert_domains import BUILTIN_TECHNIQUES
from palamedes_sdk.expert_prompt import expert_prompt
from palamedes_sdk.expert_review import prepare_module_prompt, preview_module_prompt, verify_module_prompt
from test_domain_catalogs import names
from test_expert_review import StageProvider
from test_quant_handoff import cli
from test_review_term_limit import NarrowingProvider


CITATIONS = "Citation Verification"
VINTAGE = "Data Vintage"
ROWS = "Row-Level Validation"
DOMAINS = ("quant", "collection")
MISSION = "기획 인용 검증, 정정 전 수치와 원본 행 검증을 진행해"


class EvidenceTechniqueTests(unittest.TestCase):
    def test_module_selection_in_both_languages(self):
        for domain, term, action, check, texts in (
            ("planning", CITATIONS, "근거 ID", "다른 실행 기록",
             ("인용 원문 대조", "기획의 인용 근거를 검증해", "Check each citation against the original.")),
            ("quant", VINTAGE, "정정값", "등록 시각",
             ("정정본 반영 시점을 점검해", "최초 발표치를 비교해", "Compare data vintages.")),
            ("collection", ROWS, "등록된 필드", "다른 행",
             ("원본 레코드를 대조해", "원본 행을 검증해", "Check the registered fields with the source row.")),
        ):
            for text in texts:
                with self.subTest(text=text):
                    guidance = expert_prompt(text, domain, BUILTIN_TECHNIQUES)
                    item, = guidance["techniques"]
                    self.assertEqual(item["term"], term)
                    self.assertIn(action, item["action"])
                    self.assertIn(check, item["check"])
                    self.assertIn("#", item["source"])
                    for other in {"planning", *DOMAINS} - {domain}:
                        self.assertFalse(expert_prompt(text, other, BUILTIN_TECHNIQUES))

    def test_exclusions_read_only_and_unrelated_requests(self):
        for text in (
            "정정 전 지표와 원본 행 검증은 제외해", "원본 행 검증 결과만 보여줘", "인용문을 검증하지 마",
            "인용문 서식을 편집해", "원본 행 높이를 조정해", "문서 정정 이력을 정리해",
            "Do not verify citations or check row validation.", "Show the release vintage.",
            "Review vintage cars.", "Keep the current citation sources unchanged.",
        ):
            with self.subTest(text=text):
                report = preview_planning_prompt({"mission": text}, supporting_domains=DOMAINS, expert_depth=4)
                self.assertEqual(report["guidance"], {})
                self.assertEqual(report["calls"]["with_repair"], 2)

    def test_combined_mission_preserves_budget_and_supporting_domains(self):
        mission = {"mission": MISSION}
        self.assertEqual(names(preview_planning_prompt(mission)["guidance"]), [CITATIONS])
        for depth, calls in ((None, 2), (0, 2), (2, 6), (3, 7), (4, 8)):
            with self.subTest(depth=depth):
                result = preview_planning_prompt(mission, expert_depth=depth, supporting_domains=DOMAINS)
                self.assertCountEqual(names(result["guidance"]), [] if depth == 0 else [CITATIONS, VINTAGE, ROWS])
                self.assertEqual(result["calls"]["minimum"], calls)
                self.assertFalse(result["execution_authority_issued"])
        limited = dict(mission, non_goals=["인용문 검증"], constraints=["정정 전 수치는 그대로"])
        preview = preview_planning_prompt(limited, supporting_domains=DOMAINS, expert_depth=2, expert_term_limit=1)
        self.assertEqual(names(preview["guidance"]), [ROWS])
        self.assertNotIn("D2b", preview["review_stages"])

    def test_host_verifies_repaired_prompt_with_the_same_guidance(self):
        for host, text, term in (
            (quant_module(self.fail), "첫 발표값과 정정값을 비교해", VINTAGE),
            (collection_module(self.fail), "원본 행과 적재 행을 대조해", ROWS),
        ):
            with self.subTest(domain=host.domain):
                settings = dict(depth=2, max_calls=6)
                preview = preview_module_prompt(host, text, **settings)
                checkpoints = []
                packet = prepare_module_prompt(host, text, StageProvider(repair=True), expected_preview=preview,
                                               checkpoint=checkpoints.append, **settings)
                self.assertEqual(packet["review"]["selected"], "D7")
                self.assertEqual(packet["guidance"], preview["guidance"])
                result = verify_module_prompt(host, text, packet, expected_preview=preview)
                self.assertEqual(names(result), [term])
                resumed = StageProvider()
                replay = prepare_module_prompt(host, text, resumed, resume=checkpoints[3], **settings)
                self.assertEqual(replay, packet)
                self.assertEqual(resumed.calls, ["D7", "D6b"])

    def test_narrowing_keeps_original_actions_and_checks(self):
        mission = {"mission": MISSION}
        settings = dict(supporting_domains=DOMAINS, expert_depth=2, expert_term_limit=1,
                        planning_stage="direction", max_calls=7)
        preview = preview_planning_prompt(mission, bind_inputs=True, **settings)
        self.assertEqual(preview["review_stages"], ["D1", "D2", "D2b", "D5", "D6"])
        provider, receipts = NarrowingProvider(choice={"terms": [CITATIONS]}), []
        result = generate_planning_brief(mission, provider, expected_preview=preview, record=receipts.append, **settings)
        citation, = [t for t in preview["guidance"]["techniques"] if t["term"] == CITATIONS]
        self.assertEqual(provider.calls, preview["review_stages"])
        self.assertEqual(len(provider.plans), 2)
        for payload in provider.plans:
            self.assertEqual(payload["expert_prompt"]["techniques"], [citation])
            self.assertEqual(payload["mission"], mission)
        receipt, = receipts
        checked = verify_planning_generation(result, receipt, fingerprint(receipt), mission_record=mission,
                                              expected_preview=preview)
        self.assertEqual(checked["reviewed_terms"], [CITATIONS])
        self.assertEqual(checked["call_count"], 7)
        self.assertFalse(checked["execution_authority_issued"])

    def test_previous_profile_requires_its_own_preview(self):
        forbidden = Mock(side_effect=AssertionError("unexpected callback"))
        host = quant_module(forbidden)
        previous = replace(host, techniques=tuple(row for row in host.techniques if row.term != VINTAGE))
        text = "백테스트에서 정정 전 수치를 비교해"
        preview = preview_module_prompt(previous, text, depth=2)
        packet = prepare_module_prompt(previous, text, StageProvider(), depth=2, expected_preview=preview)
        self.assertEqual(names(verify_module_prompt(previous, text, packet)), ["Point-in-Time Analysis"])
        with self.assertRaisesRegex(ValueError, "match"):
            verify_module_prompt(host, text, packet)
        with self.assertRaisesRegex(ValueError, "preview"):
            prepare_module_prompt(host, text, forbidden, depth=2, expected_preview=preview)
        forbidden.assert_not_called()

    def test_exported_catalog_and_cli_match_the_sdk(self):
        with tempfile.TemporaryDirectory() as folder:
            table = Path(folder) / "기법.tsv"
            cli(folder, "expert-catalog", "--output", table)
            self.assertEqual(read_catalogs(table), BUILTIN_TECHNIQUES)
            mission = {"mission": MISSION}
            source = Path(folder) / "mission.json"
            source.write_text(json.dumps(mission), encoding="utf-8")
            preview = cli(folder, "prompt-preview", "--mission", source, "--expert-catalog", table,
                          "--expert-domain", "quant", "--expert-domain", "collection",
                          "--expert-depth", "2", "--expert-term-limit", "2", "--max-calls", "6")
            self.assertEqual(preview, preview_planning_prompt(mission, supporting_domains=DOMAINS, expert_depth=2,
                                                              expert_term_limit=2, max_calls=6))
            self.assertFalse(preview["calls"]["can_start"])
