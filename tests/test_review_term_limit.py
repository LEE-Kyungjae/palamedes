"""Term shortlists must agree across review, execution, resume and offline replay."""

import json
import unittest
from copy import deepcopy
from unittest.mock import Mock

from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, preview_planning_prompt, verify_planning_generation
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.expert_domains import COLLECTION, PLANNING, QUANT
from palamedes_sdk.expert_prompt import expert_prompt
from palamedes_sdk.expert_review import (
    prepare_module_prompt, preview_module_prompt, review_call_budget, run_prompt_review, verify_module_prompt,
)
from palamedes_sdk.modules import Module, run_module
from test_expert_review import StageProvider
from test_palamedes_planning_brief import direction_brief


REQUEST = "백테스트와 데이터 수집의 승인 조건을 검토해"
DOMAINS = ("quant", "collection")
ALL = PLANNING + QUANT + COLLECTION
GATE = "Decision Gate"
CAPTURE = "Source Capture"
TIME = "Point-in-Time Analysis"


def names(guidance):
    return [t["term"] for t in guidance["techniques"]]


def module():
    return Module("planning", "1", ALL, lambda inputs, advice: {"applied": advice},
                  lambda *_: ("sample",), supporting_domains=DOMAINS)


class NarrowingProvider(StageProvider):
    provider_name = "test"
    model = "fixture"

    def __init__(self, *, choice=None, **options):
        super().__init__(**options)
        self.choice = {"terms": [TIME]} if choice is None else choice
        self.plans = []
        self.last_usage = {"total_tokens": 10}

    def __call__(self, stage, data):
        result = super().__call__(stage, data)
        return self.choice if stage == "D2b" else result

    def stream(self, messages):
        data = json.loads(messages[-1]["content"])
        if "stage" in data:
            yield json.dumps(self(data["stage"], data))
        else:
            self.plans.append(data)
            yield json.dumps(direction_brief("verified"))


class TermLimitTests(unittest.TestCase):
    def test_raw_review_rejects_duplicate_or_invalid_candidates_before_any_call(self):
        provider = NarrowingProvider()
        for rows in (None, [], [{}], [None], [{"term": 7}], [{"term": " "}],
                     [{"term": GATE}, {"term": GATE}], [{"term": GATE}, {"term": "Ｄｅｃｉｓｉｏｎ  GATE"}]):
            with self.subTest(rows=rows):
                guidance = {"techniques": rows}
                with self.assertRaises(ValueError):
                    review_call_budget(guidance, depth=2, term_limit=1)
                with self.assertRaises(ValueError):
                    run_prompt_review(REQUEST, guidance, provider, depth=2, term_limit=1)
        self.assertFalse(provider.calls)

    def test_collection_and_quant_select_without_running_adapters(self):
        forbidden = Mock(side_effect=AssertionError("Unexpected adapter call"))
        for host, prompt, chosen in (
            (collection_module(forbidden), "원본 수집과 데이터 계보 검토", "Data Lineage"),
            (quant_module(forbidden), "백테스트와 확률 예측 비교", "Brier Score"),
        ):
            with self.subTest(domain=host.domain):
                preflight = preview_module_prompt(host, prompt, depth=2, term_limit=1)
                self.assertEqual(preflight["calls"]["minimum"], 5)
                provider = NarrowingProvider(choice={"terms": [chosen]})
                packet = prepare_module_prompt(host, prompt, provider, depth=2, term_limit=1, max_calls=5)
                self.assertEqual(names(verify_module_prompt(host, prompt, packet)), [chosen])
        forbidden.assert_not_called()

    def test_planning_without_excess_candidates_needs_no_selection(self):
        for request, expected in (("Choose the next step.", []), ("승인 조건 검토", [GATE])):
            provider, receipts = NarrowingProvider(), []
            mission = {"mission": request}
            result = generate_planning_brief(mission, provider, planning_stage="direction", expert_depth=2,
                                             expert_term_limit=1, record=receipts.append)
            self.assertNotIn("D2b", provider.calls)
            self.assertNotIn("expert_candidates", result)
            self.assertEqual(result["call_count"], 6 if expected else 2)
            receipt, = receipts
            report = verify_planning_generation(result, receipt, fingerprint(receipt), mission_record=mission)
            self.assertTrue(report["inputs_checked"])
            self.assertEqual(report.get("reviewed_terms", []), expected)

    def test_conditional_step_counts_and_payloads_across_depths(self):
        m = module()
        local = expert_prompt(REQUEST, "planning", ALL, supporting_domains=DOMAINS)
        self.assertEqual(set(names(local)), {GATE, CAPTURE, TIME})
        for depth in (2, 3, 4):
            for limit in (None, 1, 2, 3, 10):
                for repair in (True, False):
                    with self.subTest(depth=depth, limit=limit, repair=repair):
                        narrowed = limit in (1, 2)
                        count = depth + 2 + int(narrowed)
                        total = count + 2 * int(repair)
                        params = dict(depth=depth, term_limit=limit)
                        preview = preview_module_prompt(m, REQUEST, max_calls=total, **params)
                        budget = review_call_budget(local, **params)
                        self.assertEqual(budget.minimum, count)
                        self.assertEqual(budget.with_repair, count + 2)
                        self.assertEqual(preview["calls"]["minimum"], count)
                        self.assertEqual(preview["calls"]["with_repair"], count + 2)
                        self.assertEqual(preview["guidance"], local)
                        self.assertEqual(preview.get("term_limit"), limit)
                        provider = NarrowingProvider(repair=repair)
                        packet = prepare_module_prompt(m, REQUEST, provider, max_calls=total, **params)
                        expected = preview["review_stages"] + (preview["repair_stages"] if repair else [])
                        self.assertEqual(provider.calls, expected)
                        self.assertEqual(len(provider.calls), total)
                        self.assertEqual("D2b" in provider.calls, narrowed)
                        applied = [TIME] if narrowed else names(local)
                        if narrowed:
                            self.assertEqual(provider.calls[:3], ["D1", "D2", "D2b"])
                            self.assertEqual(provider.inputs[2]["term_limit"], limit)
                            self.assertEqual(provider.inputs[2]["meanings"], packet["stages"]["D2"])
                        for payload in provider.inputs[3 if narrowed else 2:]:
                            self.assertEqual(payload["original"], REQUEST)
                            self.assertEqual(names(payload["guidance"]), applied)
                            self.assertEqual(payload["meanings"], {t: packet["stages"]["D2"][t] for t in applied})
                        review = packet["review"]
                        self.assertEqual(review["version"], "expert-review/1" if limit is None else "expert-review/2")
                        self.assertEqual(review.get("term_limit"), limit)
                        if limit is not None:
                            self.assertEqual(review["selected_terms"], applied)
                        result = run_module(m, REQUEST, {}, prepared_prompt=packet, record=lambda _: None)
                        advice = verify_module_prompt(m, REQUEST, packet, outcome=result)
                        self.assertEqual(names(advice), applied)
                        self.assertEqual(result.output["applied"], advice)
                        self.assertEqual(result.receipt["terms"], names(local))

    def test_limits_reject_invalid_depths_and_types_without_charging(self):
        m = module()
        forbidden = Mock(side_effect=AssertionError("Unexpected call"))
        for depth, limit in ((0, 1), (None, 1), (2, False), (2, -1), (2, 0), (3, 1.5), (3, "1")):
            with self.subTest(depth=depth, limit=limit):
                opts = dict(depth=depth, term_limit=limit)
                with self.assertRaises(ValueError):
                    preview_module_prompt(m, REQUEST, **opts)
                with self.assertRaises(ValueError):
                    prepare_module_prompt(m, REQUEST, forbidden, **opts)
                with self.assertRaises(ValueError):
                    generate_planning_brief({"mission": REQUEST}, forbidden, expert_depth=depth,
                                             expert_term_limit=limit)
        self.assertIsNone(prepare_module_prompt(m, "no match", forbidden, depth=3, term_limit=1, max_calls=0))
        forbidden.assert_not_called()

    def test_invalid_shortlist_cannot_redefine_terms_or_consume_later_calls(self):
        for choice in ({}, {"terms": None}, {"terms": {}}, {"terms": TIME}, {"terms": []},
                       {"terms": ["unknown"]}, {"terms": [TIME, TIME]}, {"terms": [TIME, GATE, CAPTURE]},
                       {"terms": [[]]}, {"terms": [True]}, {"terms": [TIME.lower()]},
                       {"terms": [TIME], "meanings": {TIME: "changed"}}):
            with self.subTest(choice=choice):
                provider, saved = NarrowingProvider(choice=choice), []
                with self.assertRaisesRegex(ValueError, "D2b"):
                    prepare_module_prompt(module(), REQUEST, provider, depth=4, term_limit=2, checkpoint=saved.append)
                self.assertEqual(provider.calls, ["D1", "D2", "D2b"])
                self.assertEqual(len(saved), 2)
                retry = NarrowingProvider()
                prepare_module_prompt(module(), REQUEST, retry, depth=4, term_limit=2, resume=saved[-1])
                self.assertEqual(retry.calls[0], "D2b")

    def test_interrupted_selection_and_repair_use_one_budget(self):
        m = module()
        states, first = [], NarrowingProvider(repair=True)
        opts = dict(depth=2, term_limit=1, checkpoint=states.append)
        for cap in (4, 5):
            with self.assertRaisesRegex(ValueError, "budget"):
                prepare_module_prompt(m, REQUEST, first, max_calls=cap, **opts)
            if cap == 4:
                self.assertEqual(first.calls, [])
        self.assertEqual(first.calls, ["D1", "D2", "D2b", "D5", "D6"])
        before, after = states[1], states[2]
        for saved in (before, after, states[-1]):
            for other in (None, 2, 3):
                forbidden = NarrowingProvider()
                with self.assertRaisesRegex(ValueError, "checkpoint"):
                    prepare_module_prompt(m, REQUEST, forbidden, depth=2, term_limit=other, resume=saved)
                self.assertEqual(forbidden.calls, [])
        retry = NarrowingProvider()
        packet = prepare_module_prompt(m, REQUEST, retry, max_calls=7, resume=states[-1], **opts)
        self.assertEqual(retry.calls, ["D7", "D6b"])
        self.assertEqual(packet["review"]["selected"], "D7")
        for count, state in enumerate(states, 1):
            fresh = NarrowingProvider(repair=True)
            wire = json.loads(json.dumps(state, sort_keys=True))
            actual = prepare_module_prompt(m, REQUEST, fresh, depth=2, term_limit=1, resume=wire, max_calls=7)
            self.assertEqual(actual, packet)
            self.assertEqual(fresh.calls, (first.calls + retry.calls)[count:])

    def test_planning_propagates_the_shortlist_and_rechecks_the_original_candidates(self):
        mission = {"mission": REQUEST, "consequential_choice": "Which source?", "success_signal": "No gaps."}
        original = deepcopy(mission)
        params = dict(expert_depth=3, expert_term_limit=2, supporting_domains=DOMAINS, max_calls=8)
        preview = preview_planning_prompt(mission, **params)
        self.assertEqual(preview["calls"]["minimum"], 8)
        self.assertEqual(preview["review_stages"], ["D1", "D2", "D2b", "D3", "D5", "D6"])
        # Respect the original order of relevance, even if the model reverses it.
        wanted = [t for t in names(preview["guidance"]) if t in (TIME, GATE)]
        provider = NarrowingProvider(choice={"terms": list(reversed(wanted))})
        receipts, states = [], []
        output = generate_planning_brief(mission, provider, planning_stage="direction", record=receipts.append,
                                         review_checkpoint=states.append, **params)
        self.assertEqual(mission, original)
        self.assertEqual(len(states), 6)
        self.assertEqual(len(provider.plans), 2)
        self.assertEqual(output["call_count"], 8)
        self.assertEqual(output["expert_candidates"], preview["guidance"]["techniques"])
        self.assertEqual(receipts[0]["terms"], names(preview["guidance"]))
        self.assertEqual(names(output["expert_prompt"]), wanted)
        self.assertEqual(output["expert_review"]["selected_terms"], wanted)
        self.assertEqual(output["planning_inputs"]["expert_term_limit"], 2)
        for payload in provider.plans:
            self.assertEqual(payload["expert_prompt"], output["expert_prompt"])
            self.assertNotIn(CAPTURE, str(payload["expert_prompt"]))
            gate = next(t for t in payload["expert_prompt"]["techniques"] if t["term"] == GATE)
            self.assertEqual(gate["source_fields"], ["consequential_choice", "success_signal"])
        receipt, = receipts
        report = verify_planning_generation(output, receipt, fingerprint(receipt), mission_record=mission)
        self.assertEqual(report["reviewed_terms"], wanted)
        self.assertTrue(report["inputs_checked"])
        self.assertFalse(report["execution_authority_issued"])
        retry = NarrowingProvider()
        result = generate_planning_brief(mission, retry, planning_stage="direction", resume_review=states[2], **params)
        self.assertEqual(retry.calls, ["D3", "D5", "D6"])
        self.assertEqual(result["review_resume"]["reused_calls"], 3)
        self.assertEqual(result["review_resume"]["new_calls"], 5)
        self.assertEqual(result["expert_prompt"], output["expert_prompt"])
        for path, value in (
            (("expert_stages", "D2b", "terms"), [CAPTURE]),
            (("expert_review", "selected_terms"), [CAPTURE]),
            (("expert_review", "term_limit"), 3),
            (("expert_candidates", 0, "source"), "edited"),
            (("expert_prompt", "techniques", 0, "action"), "edited"),
            (("planning_inputs", "expert_term_limit"), 1),
        ):
            updated = deepcopy(output)
            target = updated
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            record = dict(receipt, output_id=fingerprint(updated))
            with self.subTest(path=path), self.assertRaises(ValueError):
                verify_planning_generation(updated, record, fingerprint(record), mission_record=mission)
