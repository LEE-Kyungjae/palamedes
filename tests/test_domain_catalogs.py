"""Exercise shared terminology, module-specific aliases and replayable prompt checks."""

from dataclasses import asdict, replace
import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from palamedes_planning_brief import (
    generate_planning_brief, preview_planning_prompt, verify_planning_generation,
)
from palamedes_sdk.expert_domains import COLLECTION, PLANNING, QUANT, domain_techniques, planning_techniques
from palamedes_sdk.expert_prompt import Technique, expert_prompt, load_techniques, merge_techniques
from palamedes_sdk.expert_review import prepare_module_prompt, preview_module_prompt, verify_module_prompt
from palamedes_sdk.evidence_modules import collection_module, quant_module
from test_review_term_limit import NarrowingProvider


CLI = Path(__file__).resolve().parents[1] / "palamedes.py"


def names(guidance):
    return [item["term"] for item in guidance.get("techniques", [])]


def write_table(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(Technique.__annotations__), delimiter="\t")
        writer.writeheader()
        writer.writerows(asdict(row) for row in rows)


class DomainCatalogTests(unittest.TestCase):
    def test_work_requests_match_their_domain_only(self):
        cases = {
            "planning": {
                "대안 비교를 진행해": "Decision Analysis",
                "Compare alternatives under a fixed budget.": "Decision Analysis",
                "진행 여부를 가를 통과 기준을 작성해": "Decision Gate",
                "모듈 간 입출력 계약을 검증해": "Interface Contract",
                "반증 조건을 정해": "Validation Probe",
            },
            "quant": {
                "결정 기준 시각 이후에 도착한 정정값은 제외해": "Point-in-Time Analysis",
                "Check for look-ahead bias.": "Point-in-Time Analysis",
                "워크포워드 검증을 설계해": "Time Series Cross-Validation",
                "Run walk-forward validation on the monthly series.": "Time Series Cross-Validation",
                "브라이어 점수로 확률을 평가해": "Brier Score",
            },
            "collection": {
                "수집 원본의 출처와 시각을 검증해": "Source Capture",
                "Retain the raw capture and its metadata.": "Source Capture",
                "원본에서 정제 행까지 변환 경로를 추적해": "Data Lineage",
                "원본 파일의 체크섬을 검증해": "Fixity Check",
                "Check file integrity against the stored checksum.": "Fixity Check",
                "중복 수집을 막아": "Deduplication",
                "Detect duplicate records after retry.": "Deduplication",
            },
        }
        for domain, requests in cases.items():
            for text, expected in requests.items():
                with self.subTest(domain=domain, text=text):
                    result = expert_prompt(text, domain, PLANNING + QUANT + COLLECTION)
                    self.assertEqual(names(result), [expected])
                    advice, = result["techniques"]
                    self.assertTrue(all(advice[field] for field in ("action", "check", "source")))
                    for other in set(cases) - {domain}:
                        self.assertEqual(expert_prompt(text, other, PLANNING + QUANT + COLLECTION), {})

    def test_read_only_exclusions_and_unrelated_retries_stay_quiet(self):
        for text in ("수집 원본의 출처와 시각을 확인해", "중복 수집은 제외", "파일 무결성은 유지",
                     "워크포워드 검증을 하지 마", "대안 비교 결과만 보여줘", "중복 호출 비용을 계산해",
                     "Load the recording again.", "Display the previous walk-forward evaluation."):
            with self.subTest(text=text):
                self.assertEqual(expert_prompt(text, "planning", PLANNING + QUANT + COLLECTION,
                                               supporting_domains=("quant", "collection")), {})

    def test_merged_aliases_do_not_replace_a_field_definition(self):
        gate = next(item for item in PLANNING if item.term == "Decision Gate")
        extra = replace(gate, cues="release checkpoint")
        rows = planning_techniques(catalog=(gate, extra, extra))
        self.assertEqual(len(rows), len(PLANNING))
        self.assertEqual(names(expert_prompt("Check the release checkpoint", "planning", rows)), [gate.term])
        mission = dict(mission="Choose.", consequential_choice="Ship or hold", success_signal="All checks pass")
        native = preview_planning_prompt(mission)
        joined = preview_planning_prompt(mission, techniques=rows)
        self.assertEqual(joined, native)
        self.assertEqual(joined["guidance"]["techniques"][0]["source_fields"],
                         ["consequential_choice", "success_signal"])
        excluded = preview_planning_prompt(dict(mission, non_goals=["release checkpoint"]), techniques=rows)
        self.assertFalse(excluded["guidance"])
        self.assertEqual(merge_techniques([gate, gate]), (gate,))
        for field in ("action", "source", "check", "domain"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "Conflicting"):
                merge_techniques([gate, replace(gate, **{field: "other"})])

    def test_shared_and_module_tables_use_one_selection_and_preserve_the_approved_guidance(self):
        request = "대안 비교와 워크포워드 검증, 파일 무결성 검증을 진행해"
        domains = ("quant", "collection")
        shared = tuple(row for row in (*PLANNING, *QUANT, *COLLECTION) if row.term in {
            "Decision Analysis", "Time Series Cross-Validation", "Fixity Check",
        })
        rows = planning_techniques(domains, (*shared, *shared))
        settings = dict(techniques=rows, supporting_domains=domains, expert_depth=2,
                        expert_term_limit=1, max_calls=7)
        mission = {"mission": request}
        preview = preview_planning_prompt(mission, **settings)
        self.assertCountEqual(names(preview["guidance"]), [row.term for row in shared])
        self.assertEqual(preview["calls"]["minimum"], 7)
        provider = NarrowingProvider(choice={"terms": ["Fixity Check"]})
        records = []
        result = generate_planning_brief(mission, provider, planning_stage="direction",
                                         record=records.append, **settings)
        self.assertEqual(provider.calls, ["D1", "D2", "D2b", "D5", "D6"])
        for payload in provider.plans:
            self.assertEqual(names(payload["expert_prompt"]), ["Fixity Check"])
            advice, = payload["expert_prompt"]["techniques"]
            self.assertIn("바이트", advice["check"])
        receipt, = records
        from palamedes_observe import fingerprint
        report = verify_planning_generation(result, receipt, fingerprint(receipt), mission_record=mission)
        self.assertEqual(report["reviewed_terms"], ["Fixity Check"])
        self.assertFalse(report["execution_authority_issued"])

    def test_quant_and_collection_keep_domain_review_separate_from_execution(self):
        for host, text, chosen in (
            (quant_module(self.fail), "브라이어 점수와 워크포워드 검증을 비교해", "Time Series Cross-Validation"),
            (collection_module(self.fail), "파일 무결성과 중복 수집을 검증해", "Deduplication"),
        ):
            preview = preview_module_prompt(host, text, depth=2, term_limit=1)
            self.assertEqual(preview["calls"]["minimum"], 5)
            invoke = NarrowingProvider(choice={"terms": [chosen]})
            packet = prepare_module_prompt(host, text, invoke, depth=2, term_limit=1, max_calls=5)
            self.assertEqual(names(verify_module_prompt(host, text, packet)), [chosen])

    def test_repeated_files_can_add_a_domain_but_cannot_silently_override_another_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            one, two = root / "first.tsv", root / "second.tsv"
            mission = root / "mission.json"
            mission.write_text(json.dumps({"mission": "표본 수와 수집 지연을 검증해"}), encoding="utf-8")
            sample = Technique("planning", "Sampling", "표본 수", "Select a sample", "Check size", "manual")
            lag = Technique("collection", "Lag", "수집 지연", "Measure lag", "Check time", "manual")
            write_table(one, [sample])
            write_table(two, [lag, sample])
            with two.open(encoding="utf-8-sig", newline="") as stream:
                self.assertIn(lag, domain_techniques("collection", catalog=load_techniques(stream)))

            def preview(*extra):
                return subprocess.run([sys.executable, "-B", str(CLI), "prompt-preview", "--mission", mission,
                                       "--expert-domain", "collection", "--expert-catalog", one,
                                       "--expert-catalog", two, *extra], cwd=folder, timeout=15,
                                      capture_output=True, text=True)

            ok = preview()
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertCountEqual(names(json.loads(ok.stdout)["guidance"]), ["Sampling", "Lag"])
            write_table(two, [lag, replace(sample, check="different")])
            failed = preview()
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("Conflicting", failed.stderr)
            self.assertNotIn("Traceback", failed.stderr)
            one.unlink()
            skipped = preview("--expert-depth", "0")
            self.assertEqual(skipped.returncode, 0, skipped.stderr)
            self.assertEqual(json.loads(skipped.stdout)["guidance"], {})
            self.assertEqual(set(root.iterdir()), {two, mission})
