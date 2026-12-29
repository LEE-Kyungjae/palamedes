import io
import json
import unittest

from palamedes_planning_brief import generate_planning_brief
from palamedes_sdk.expert_domains import COLLECTION, PLANNING, QUANT
from palamedes_sdk.expert_prompt import expert_prompt, load_techniques, refine_prompt
from test_palamedes_planning_brief import FakeProvider, direction_brief


class RecordingProvider(FakeProvider):
    def __init__(self, steps):
        super().__init__([*steps, direction_brief("draft"), direction_brief("revision")])
        self.inputs = []

    def stream(self, messages):
        self.inputs.append(json.loads(messages[-1]["content"]))
        return super().stream(messages)


class ExpertTests(unittest.TestCase):
    def test_domains_do_not_leak(self):
        rows = PLANNING + QUANT + COLLECTION
        for domain, term in [("planning", "Validation Probe"), ("quant", "Point-in-Time Analysis"),
                             ("collection", "Source Capture")]:
            result = expert_prompt("가설 데이터 수집 백테스트", domain, rows)
            self.assertEqual([item["term"] for item in result["techniques"]], [term])
            for field in ("source", "action", "check"):
                self.assertTrue(result["techniques"][0][field])
        self.assertEqual(expert_prompt("가설", "unknown", rows), {})

    def test_explicit_exclusions(self):
        for request in ("가설은 제외", "가설 그대로 전달", "가설 용어 보강 없이",
                        "skip hypothesis", "hypothesistest", "가설 유지"):
            self.assertEqual(expert_prompt(request, "planning", PLANNING), {})

    def test_external_catalog(self):
        header = "domain\tterm\tcues\taction\tcheck\tsource\n"
        row = "new\tTechnique\tcue|기법\tapply\tverify\tmanual\n"
        rows = load_techniques(io.StringIO(header + row))
        self.assertTrue(expert_prompt("ＣＵＥ", "new", rows))
        for bad in ("", row + row, row.replace("cue", ""), row + "truncated"):
            with self.assertRaises(ValueError):
                load_techniques(io.StringIO(header + bad))

    def test_skip_requests_do_not_spend_review_calls(self):
        for request in ("용어 보강은 꺼. 승인 조건을 검토해", "승인 조건. 용어보강 금지",
                        "승인 조건은 전문용어 보강을 생략해", "그만해. 승인 조건", "승인 조건만 보여줘",
                        "승인 조건을 그대로 번역해 줘", "승인 조건을 원문 그대로", "가설 저장만 해줘",
                        "Do not enhance terminology. Review the hypothesis.",
                        "Disable expert terminology and review dependencies", "Show the hypothesis"):
            with self.subTest(request=request):
                provider = RecordingProvider([])
                generated = generate_planning_brief({"mission": request}, provider, planning_stage="direction",
                                                     expert_depth=4, max_calls=2)
                self.assertNotIn("expert_prompt", generated)
                self.assertEqual(provider.calls, 2)

    def test_selective_exclusions_keep_work_on_other_targets(self):
        for request, term in (
            ("원본 수집은 유지하되 백테스트를 개선해", "Point-in-Time Analysis"),
            ("keep the backtest, update dependencies", "Dependency Mapping"),
            ("Do not change the existing hypothesis. Review Decision Gate.", "Decision Gate"),
            ("가설 사용하지 말고 의존성을 줄여줘", "Dependency Mapping"),
            ("가설을 검증하고 결과를 보여줘", "Validation Probe"),
            ("Show results and improve the backtest", "Point-in-Time Analysis"),
            ("중단 조건을 검토해", "Decision Gate"),
        ):
            with self.subTest(request=request):
                prompt = expert_prompt(request, "planning", PLANNING + COLLECTION + QUANT,
                                       supporting_domains=("quant", "collection"))
                self.assertEqual([row["term"] for row in prompt["techniques"]], [term])

    def test_planning_default_and_bypass(self):
        mission = {"mission": {"mission_statement": "가설 검증", "non_goals": ["의존성"]}}
        for depth in (None, 0):
            provider = RecordingProvider([])
            result = generate_planning_brief(mission, provider, planning_stage="direction",
                                             expert_depth=depth, context="승인 조건")
            self.assertEqual(result["call_count"], 2)
            self.assertFalse(result["execution_authority_issued"])
            for payload in provider.inputs:
                self.assertEqual(payload["mission"], mission["mission"])
                self.assertEqual(payload["bounded_context"], "승인 조건")
                if depth == 0:
                    self.assertNotIn("expert_prompt", payload)
                else:
                    self.assertEqual(payload["expert_prompt"], result["expert_prompt"])
                    self.assertEqual(len(payload["expert_prompt"]["techniques"]), 1)

    def test_refinement_rechecks_missing_terms(self):
        steps = [{"text": "criteria"}, {"Decision Gate": "stop if unsupported"},
                 {"text": "rules"}, {"text": "bounded rules"}, {"text": "missing"},
                 {"pass": True, "issues": []}, {"text": "Check Decision Gate evidence"},
                 {"pass": True, "issues": []}]
        provider = RecordingProvider(steps)
        result = generate_planning_brief({"mission": "승인 조건"}, provider,
                                         planning_stage="direction", expert_depth=4)
        self.assertEqual(result["call_count"], 10)
        self.assertEqual(len(result["provider_usage"]), 10)
        self.assertEqual(list(result["expert_stages"]), "D1 D2 D3 D4 D5 D6 D7 D6b".split())
        self.assertEqual(provider.inputs[6]["missing"], ["Decision Gate"])
        for payload in provider.inputs[-2:]:
            self.assertEqual(payload["expert_prompt"]["reviewed_prompt"], steps[6]["text"])
        for step in provider.inputs[:8]:
            self.assertEqual(json.loads(step["original"]), {"mission": "승인 조건"})

    def test_bounded_review(self):
        guidance = expert_prompt("가설", "planning", PLANNING)
        for depth in (2, 3, 4):
            for passed in (True, False):
                calls = []

                def invoke(stage, inputs):
                    calls.append(stage)
                    if stage == "D2":
                        return {"Validation Probe": "check uncertainty"}
                    if stage.startswith("D6"):
                        return {"pass": passed, "issues": [] if passed else ["scope"]}
                    return {"text": "Validation Probe for the original assumption"}

                if passed:
                    refine_prompt("가설", guidance, invoke, depth=depth)
                    self.assertEqual(len(calls), depth + 2)
                else:
                    with self.assertRaisesRegex(ValueError, "failed review"):
                        refine_prompt("가설", guidance, invoke, depth=depth)
                    self.assertEqual(calls[-2:], ["D7", "D6b"])

    def test_invalid_depth_and_mapping_fail_before_brief(self):
        for depth, steps in [(1, []), (2, [{"text": "criteria"}, {"unrelated": "term"}])]:
            provider = RecordingProvider(steps)
            with self.assertRaises(ValueError):
                generate_planning_brief({"mission": "가설"}, provider, expert_depth=depth)
            self.assertEqual(provider.calls, len(steps))
