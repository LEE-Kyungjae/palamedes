"""Cross-check exported module tables with execution, including local aliases and failed writes."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest

from palamedes_planning_brief import preview_planning_prompt
from palamedes_sdk.expert_catalog import export_catalog, read_catalogs
from palamedes_sdk.expert_domains import COLLECTION, PLANNING, QUANT, domain_techniques
from palamedes_sdk.expert_prompt import Technique, load_techniques
from palamedes_sdk.local_files import write_new_json, write_new_text
from test_quant_handoff import cli


class CatalogExportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.output = self.root / "module.tsv"

    def test_exports_all_builtins_in_prompt_order_and_round_trips_byte_for_byte(self):
        summary = cli(self.root, "expert-catalog", "--output", self.output)
        expected = PLANNING + QUANT + COLLECTION
        self.assertEqual(summary, dict(techniques=len(expected), domains=dict(planning=len(PLANNING),
                                      quant=len(QUANT), collection=len(COLLECTION)),
                                      sha256=sha256(self.output.read_bytes()).hexdigest()))
        self.assertEqual(read_catalogs(self.output), expected)
        again = self.root / "again.tsv"
        # Reordering domain flags cannot change how ties are broken.
        flags = [arg for domain in ("collection", "quant", "planning") for arg in ("--domain", domain)]
        self.assertEqual(cli(self.root, "expert-catalog", "--expert-catalog", self.output,
                             "--output", again, *flags), summary)
        self.assertEqual(again.read_bytes(), self.output.read_bytes())
        self.assertEqual(set(self.root.iterdir()), {self.output, again})
        if os.name == "posix":
            self.assertEqual(again.stat().st_mode & 0o077, 0)

    def test_selected_profiles_match_plain_and_structured_planning_guidance(self):
        gate = next(t for t in PLANNING if t.term == "Decision Gate")
        extra = replace(gate, cues="release checkpoint|통과 기준")
        table = self.root / "project.tsv"
        export_catalog(table, domains=["planning"], catalog=(extra,))
        notes = self.root / "local.tsv"
        notes.write_text("domain\tterm\tcues\taction\tcheck\tsource\n"
                         "audit\tReplay Check\t재검증\tReplay\tCompare both\tguide\n", encoding="utf-8-sig")
        flags = ("--expert-catalog", table, "--expert-catalog", notes)
        summary = cli(self.root, "expert-catalog", "--domain", "audit", "--domain", "planning",
                      *flags, "--output", self.output)
        self.assertEqual(summary["domains"], {"planning": len(PLANNING), "audit": 1})
        rows = read_catalogs(self.output)
        self.assertEqual(rows, domain_techniques("planning", ("audit",), read_catalogs([table, notes])))
        entry = next(t for t in rows if t.term == gate.term)
        self.assertEqual(entry.cues.split("|").count("통과 기준"), 1)
        self.assertEqual(entry.cues.split("|").count("release checkpoint"), 1)
        settings = dict(expert_depth=2, expert_diagnostic=True, expert_term_limit=1,
                        supporting_domains=("audit",), techniques=rows, bind_inputs=True)
        for mission in ({"mission": "release checkpoint와 재검증을 설계해"},
                        {"mission": "재검증", "consequential_choice": "ship", "success_signal": "clean"},
                        {"mission": "release checkpoint", "non_goals": ["승인 조건"]}):
            path = self.root / "mission.json"
            path.write_text(json.dumps(mission), encoding="utf-8")
            options = ("prompt-preview", "--mission", path, "--expert-domain", "audit", "--expert-depth", "2",
                       "--expert-diagnostic", "--expert-term-limit", "1", "--bind-inputs")
            actual = cli(self.root, *options, "--expert-catalog", self.output)
            self.assertEqual(actual, cli(self.root, *options, *flags))
            self.assertEqual(actual, preview_planning_prompt(mission, **settings))

    def test_quoted_fields_and_non_ascii_round_trip_without_newline_conversion(self):
        row = Technique("audit", "보관", "문서|기록", 'Apply "audit"\twhen requested', "a\rb\nc\r\nd", "local guide")
        result = export_catalog(self.output, domains=("audit",), catalog=[row])
        self.assertEqual(result["domains"], {"audit": 1})
        self.assertEqual(read_catalogs(self.output), (row,))
        self.assertEqual(result["sha256"], sha256(self.output.read_bytes()).hexdigest())

    def test_bad_domains_unknown_fields_and_ambiguous_terms_never_publish(self):
        for options in (dict(domains="planning"), dict(domains=[" "]), dict(domains=[None]),
                        dict(domains=["unknown"]), dict(catalog=(None,)),
                        dict(catalog=[replace(PLANNING[0], action="different")])):
            with self.assertRaises(ValueError):
                export_catalog(self.output, **options)
        bad = self.root / "invalid.tsv"
        header = "domain\tterm\tcues\taction\tcheck\tsource\n"
        for data in ("", header, header + 'audit\tCheck\tx\ta\tb\t"unclosed\n',
                     header + "audit\tCheck\tx\ta\tb\tc\textra\n", header + "audit\tCheck\tx\ta\tb\n"):
            with self.assertRaises(ValueError):
                load_techniques(StringIO(data))
            bad.write_text(data, encoding="utf-8")
            cli(self.root, "expert-catalog", "--expert-catalog", bad, "--output", self.output, success=False)
        bad.write_text(header + "collection\tSource Capture\tx\ta\tb\tc\n", encoding="utf-8")
        args = ("expert-catalog", "--expert-catalog", bad, "--output", self.output)
        cli(self.root, *args, success=False)
        cli(self.root, *args, "--domain", "missing", success=False)
        self.assertEqual(list(self.root.iterdir()), [bad])
        cli(self.root, *args, "--domain", "quant")
        self.assertEqual(read_catalogs(self.output), QUANT)

    def test_exclusive_publication_preserves_sources_symlinks_and_failure_cleanup(self):
        def writer(domain):
            try:
                export_catalog(self.output, domains=[domain])
            except ValueError as exc:
                self.assertIn("already exists", str(exc))
                return None
            return domain

        with ThreadPoolExecutor(max_workers=3) as workers:
            winner, = filter(None, workers.map(writer, ["planning", "quant", "collection"]))
        self.assertEqual(read_catalogs(self.output), domain_techniques(winner))
        original = self.output.read_bytes()
        cli(self.root, "expert-catalog", "--expert-catalog", self.output, "--output", self.output, success=False)
        link = self.root / "linked"
        link.symlink_to(self.output)
        with self.assertRaisesRegex(ValueError, "already exists"):
            export_catalog(link)
        with self.assertRaises(ValueError):
            write_new_json(self.root / "other.json", {"value": float("nan")})
        with self.assertRaises(ValueError):
            write_new_text(self.root / "other.tsv", "\ud800")
        self.assertEqual(set(self.root.iterdir()), {self.output, link})
        self.assertEqual(self.output.read_bytes(), original)


class ModuleVocabularyTests(unittest.TestCase):
    def test_decimal_arithmetic_needs_quant_and_a_precision_request(self):
        mission = {"mission": "정수와 실수의 수치 정밀도 오류를 진단해"}
        self.assertFalse(preview_planning_prompt(mission)["guidance"])
        for text in (mission["mission"], "Verify numeric precision loss", "십진수 비교를 검토해"):
            with self.subTest(text=text):
                preview = preview_planning_prompt({"mission": text}, supporting_domains=("quant",))
                item, = preview["guidance"]["techniques"]
                self.assertEqual(item["term"], "Decimal Arithmetic")
                self.assertIn("증감 방향", item["action"])
                self.assertIn("반올림", item["check"])
        for text in ("십진수 비교는 제외해", "정수 수량을 비교해", "Show decimal precision error"):
            with self.subTest(text=text):
                preview = preview_planning_prompt({"mission": text}, supporting_domains=("quant",))
                self.assertFalse(preview["guidance"])

    def test_module_handoffs_do_not_imply_a_financial_method(self):
        for request, expected in (
            ("공통 코어와 기획·퀀트·수집 모듈 연동 개선", {"Interface Contract", "Source Capture"}),
            ("Planning, Quant, DataGround 수집 모듈 간 연동을 검증해", {"Interface Contract", "Source Capture"}),
            ("Review the module boundaries", {"Interface Contract"}),
            ("Verify the collection module handoff", {"Interface Contract", "Source Capture"}),
            ("수집 모듈은 제외하고 모듈 연동을 검증해", {"Interface Contract"}),
            ("모듈 연동과 백테스트를 검증해", {"Interface Contract", "Point-in-Time Analysis"}),
            ("모듈 연동 용어 보강 없이", set()),
            ("Planning, Quant, DataGround", set()),
        ):
            with self.subTest(request=request):
                result = preview_planning_prompt({"mission": request}, supporting_domains=("quant", "collection"))
                techniques = result["guidance"].get("techniques", [])
                self.assertEqual({item["term"] for item in techniques}, expected)
