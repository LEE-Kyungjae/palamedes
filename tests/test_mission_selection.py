"""Select planning techniques from a mission without treating context as a request."""

import json
import unittest
from copy import deepcopy

from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, verify_planning_generation
from palamedes_sdk.expert_domains import PLANNING, planning_techniques
from palamedes_sdk.expert_prompt import Technique, expert_prompt
from test_expert_prompt import RecordingProvider


def selected_mission(**overrides):
    return {
        "mission": "Choose the next pilot.",
        "consequential_choice": "sequence: trial a single team before expanding",
        "success_signal": "Two teams request a second trial.",
        "next_probe": "Measure repeat use for two weeks.",
        "falsifiers": ["No team repeats the task."],
        **overrides,
    }


class MissionSelectionTests(unittest.TestCase):
    def test_displaying_prior_work_and_requesting_new_work(self):
        for request in ("검증 계획만 보여줘", "가설 검증 결과를 원문 그대로 표시해줘",
                        "검증 계획 확인만 해 줘", "중지해줘", "Show the review of the hypothesis"):
            with self.subTest(request=request):
                result, _, _ = self.generate(selected_mission(mission=request), expert_depth=4, max_calls=2)
                self.assertNotIn("expert_prompt", result)
        for request in ("승인 조건을 검토하고 결과만 보여줘", "검증 계획을 수정한 뒤 보여줘",
                        "Show the file, then review the hypothesis", "Show results and improve dependencies"):
            self.assertTrue(expert_prompt(request, "planning", PLANNING), request)
        for request in ("가설 검증은 하지 말고 의존성을 개선해", "승인 조건은 놔둬. 의존성을 검토해"):
            advice = expert_prompt(request, "planning", PLANNING)
            self.assertEqual([item["term"] for item in advice["techniques"]], ["Dependency Mapping"])

    def test_catalog_distinguishes_web_sockets_from_local_sockets(self):
        unix = Technique("systems", "Unix Domain Socket", "소켓 접속", "inspect", "check", "local")
        web = Technique("systems", "WebSocket", "웹 소켓 접속", "inspect", "check", "local")
        for text, expected in (("웹소켓 접속 실패", [web.term]), ("웹 소켓 접속 실패", [web.term]),
                               ("web 소켓 접속 실패", []), ("소켓 접속 실패", [unix.term]),
                               ("웹 소켓 접속과 로컬 소켓 접속 점검", [web.term, unix.term])):
            with self.subTest(text=text):
                advice = expert_prompt(text, "systems", (unix, web))
                self.assertEqual([item["term"] for item in advice.get("techniques", [])], expected)

    def test_a_later_positive_mention_survives_exclusions(self):
        request = "keep the hypothesis. " * 200 + "Review the hypothesis."
        advice = expert_prompt(request, "planning", PLANNING)
        self.assertEqual([row["term"] for row in advice["techniques"]], ["Validation Probe"])

    def test_recomputed_digests_cannot_move_advice_to_an_unrelated_mission_field(self):
        mission = selected_mission()
        result, receipt, _ = self.generate(mission)
        for fields in (["evidence"], ["next_probe", "falsifiers"], None, []):
            with self.subTest(fields=fields):
                updated = deepcopy(result)
                updated["expert_prompt"]["techniques"][0]["source_fields"] = fields
                recorded = dict(receipt, output_id=fingerprint(updated),
                                guidance_id=fingerprint(updated["expert_prompt"]))
                with self.assertRaisesRegex(ValueError, "source fields"):
                    verify_planning_generation(updated, recorded, fingerprint(recorded), mission_record=mission)

    def test_structured_advice_must_preserve_the_action_check_and_reference(self):
        mission = selected_mission()
        result, receipt, _ = self.generate(mission)
        for key in ("action", "check", "source", "extra", "duplicate"):
            with self.subTest(key=key):
                updated = deepcopy(result)
                techniques = updated["expert_prompt"]["techniques"]
                if key == "duplicate":
                    techniques.append(deepcopy(techniques[0]))
                else:
                    techniques[0][key] = "changed"
                recorded = dict(receipt, output_id=fingerprint(updated),
                                guidance_id=fingerprint(updated["expert_prompt"]),
                                terms=[entry["term"] for entry in techniques])
                with self.assertRaisesRegex(ValueError, "source fields"):
                    verify_planning_generation(updated, recorded, fingerprint(recorded), mission_record=mission)

    def generate(self, mission, steps=(), **kwargs):
        records = []
        provider = RecordingProvider(steps)
        before = deepcopy(mission)
        result = generate_planning_brief(mission, provider, record=records.append,
                                         planning_stage="direction", **kwargs)
        self.assertEqual(mission, before)
        receipt, = records
        report = verify_planning_generation(result, receipt, fingerprint(receipt), mission_record=mission)
        self.assertEqual(report["call_count"], provider.calls)
        for payload in provider.inputs[-2:]:
            self.assertEqual(payload["mission"], mission["mission"] if isinstance(mission["mission"], dict) else mission)
            self.assertEqual(payload.get("expert_prompt"), result.get("expert_prompt"))
        return result, receipt, provider

    def test_structured_mission_keeps_target_fields_and_limits_disclosure(self):
        mission = selected_mission()
        result, receipt, _ = self.generate({"mission": mission}, max_calls=2)
        self.assertEqual(receipt["terms"], ["Decision Gate", "Validation Probe"])
        fields = {t["term"]: t["source_fields"] for t in result["expert_prompt"]["techniques"]}
        self.assertEqual(fields, {"Decision Gate": ["consequential_choice", "success_signal"],
                                  "Validation Probe": ["next_probe", "falsifiers"]})
        for field in ("next_probe", "success_signal"):
            self.assertNotIn(mission[field], str([result["expert_prompt"], receipt]))

    def test_chat_hypotheses_and_false_positive_controls(self):
        mission = {"mission": "Choose the next pilot.", "hypotheses": ["Cost falls."],
                   "next_probe": "Review cost next month."}
        result, receipt, _ = self.generate(mission)
        self.assertEqual(receipt["terms"], ["Validation Probe"])
        self.assertEqual(result["expert_prompt"]["techniques"][0]["source_fields"], ["next_probe", "hypotheses"])
        for missing in ({"next_probe": ""}, {"hypotheses": []}, {"hypotheses": [None]},
                        {"hypotheses": [" "]}, {"hypotheses": "string"}, {"next_probe": False},
                        {"next_probe": [], "consequential_choice": True, "success_signal": "x"}):
            with self.subTest(missing=missing):
                result, _, _ = self.generate({**mission, **missing}, expert_depth=4, max_calls=2)
                self.assertNotIn("expert_prompt", result)

    def test_preservation_controls_override_structured_selection(self):
        for request in ("Only show the pilot", "용어 보강 없이 진행", "그만해", "Stop", "검토 결과만 보여줘"):
            with self.subTest(request=request):
                result, _, _ = self.generate(selected_mission(mission=request), expert_depth=4, max_calls=2)
                self.assertNotIn("expert_prompt", result)
        for exclusions in ({"constraints": ["전문용어 보강은 꺼"]},
                           {"constraints": "Disable expert terminology."},
                           {"non_goals": ["Decision Gate", "Validation Probe"]},
                           {"mission": "Keep the decision gate and skip the hypothesis."}):
            with self.subTest(exclusions=exclusions):
                result, _, _ = self.generate(selected_mission(**exclusions), expert_depth=4, max_calls=2)
                self.assertNotIn("expert_prompt", result)
        for field in ("constraints", "non_goals", "rationale", "evidence", "interpretation"):
            result, _, _ = self.generate({"mission": "Choose a pilot.", field: ["의존성 백테스트"]},
                                         supporting_domains=("quant",), context="데이터 수집과 가설")
            self.assertNotIn("expert_prompt", result)

    def test_exclusions_are_targeted_and_domain_opt_in_is_explicit(self):
        for restriction in ({"constraints": ["승인 조건은 유지"]}, {"non_goals": ["Decision Gate"]},
                            {"mission": "Do not change the Decision Gate."}):
            with self.subTest(restriction=restriction):
                _, receipt, _ = self.generate(selected_mission(**restriction))
                self.assertEqual(receipt["terms"], ["Validation Probe"])
        m = selected_mission(mission="연결 모듈과 백테스트, 수집 체계를 점검해")
        domains = ("quant", "collection")
        expected = {"Interface Contract", "Point-in-Time Analysis", "Source Capture"}
        for kwargs in ({}, {"techniques": planning_techniques(domains)}):
            _, receipt, _ = self.generate(m, supporting_domains=domains, **kwargs)
            self.assertEqual(set(receipt["terms"]), expected)
        _, receipt, _ = self.generate(m)
        self.assertEqual(receipt["terms"], ["Interface Contract", "Decision Gate", "Validation Probe"])
        _, receipt, _ = self.generate(m, techniques=())
        self.assertEqual(receipt["terms"], [])
        _, receipt, _ = self.generate(m, expert_depth=0, supporting_domains=("unknown",))
        self.assertEqual(receipt["terms"], [])
        with self.assertRaisesRegex(ValueError, "domain"):
            self.generate(m, supporting_domains=("unknown",))
        with self.assertRaisesRegex(ValueError, "domain"):
            self.generate(m, techniques=PLANNING, supporting_domains=("quant",))

    def test_review_replay_and_budget_with_field_selection(self):
        m = selected_mission()
        steps = [
            {"text": "Check the pilot conditions."},
            {"Decision Gate": "When to proceed", "Validation Probe": "Test repeat use"},
            {"text": "Use the Validation Probe on repeat use. Apply the Decision Gate before expanding."},
            {"pass": True, "issues": []},
        ]
        result, receipt, provider = self.generate(m, steps, expert_depth=2, max_calls=6)
        for stage in provider.inputs[:-2]:
            self.assertEqual(json.loads(stage["original"]), m)
            self.assertEqual(stage["guidance"]["techniques"], result["expert_prompt"]["techniques"])
        with self.assertRaisesRegex(ValueError, "Mission"):
            verify_planning_generation(result, receipt, fingerprint(receipt),
                                       mission_record={**m, "falsifiers": ["different"]})
        provider = RecordingProvider(steps)
        with self.assertRaisesRegex(ValueError, "budget"):
            generate_planning_brief(m, provider, expert_depth=2, max_calls=5)
        self.assertEqual(provider.calls, 0)
