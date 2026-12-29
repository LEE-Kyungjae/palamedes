"""Check multi-source citations from verified producers through planning and offline replay."""

import json
import unittest
from copy import deepcopy

from palamedes_evidence_bundle import LANE_CAPS, MAX_TEXT_CHARS
from palamedes_mission import validate_scale_adaptive_planning_brief
from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, verify_planning_generation
from palamedes_sdk.modules import (
    CONTRACT, JOIN_CONTRACT, Module, Observation, ObservationSet, run_module, verify_receipt_chain,
)
from test_expert_prompt import RecordingProvider
from test_palamedes_planning_brief import direction_brief
from test_planning_evidence import local_observation


def projected(identity, statement, parent=None):
    module = Module("inventory", "1", (), lambda data, _: data, lambda data, _: (data["id"],),
                    observation_fields=("id", "claim"))
    outcome = run_module(module, "", dict(id=identity, claim=statement, private="original-path"),
                         record=lambda _: None, parent=parent)
    return Observation.from_dict(outcome.export_observation(parents=[] if parent is None else [parent.receipt]))


def example_set():
    common = local_observation()
    return ObservationSet((projected("a", "Day one, 105 tonnes.", common),
                           projected("b", "Day two, 110 tonnes.", common)))


def cite_all(brief, sources):
    brief["knowledge_ledger"] = [
        dict(item_id=f"source-{i}", status="observed", statement=source["statement"],
             evidence_ids=[source["evidence_id"]], validation_probe="")
        for i, source in enumerate(sources)
    ]


class ObservationSetTests(unittest.TestCase):
    def setUp(self):
        self.sources = example_set()
        self.mission = {"mission": "승인 조건"}
        self.receipts = []

    def plan(self, provider, **options):
        return generate_planning_brief(self.mission, provider, evidence=self.sources,
                                       planning_stage="direction", record=self.receipts.append, **options)

    def replay(self, generation, **overrides):
        receipt = dict(self.receipts[-1], output_id=fingerprint(generation), **overrides)
        return verify_planning_generation(generation, receipt, fingerprint(receipt),
                                          parents=self.sources.receipts(), mission_record=self.mission)

    def test_shared_ancestor_independent_source_and_nested_join(self):
        third = projected("c", "Warehouse closed.")
        self.sources = ObservationSet((*self.sources.observations, third))
        wire = json.dumps(self.sources.to_dict())
        self.assertNotIn("original-path", wire)
        self.sources = ObservationSet.from_dict(json.loads(wire))
        self.assertEqual(len(self.sources.receipts()), 4)
        sources = self.sources.checked_observations("inventory")
        provider = RecordingProvider([])
        cite_all(provider.payloads[-1], reversed(sources))
        generation = self.plan(provider)
        self.assertTrue(self.replay(generation)["valid"])
        receipt = self.receipts[-1]
        self.assertEqual(receipt["contract"], JOIN_CONTRACT)
        self.assertNotIn("parent_id", receipt)
        self.assertEqual(receipt["parent_ids"], [item.receipt_id for item in self.sources.observations])
        self.assertEqual(receipt["evidence_ids"][2:], ["a", "b", "c"])
        self.assertNotIn("Warehouse closed.", json.dumps(receipt))

        consume = Module("audit", "1", (), lambda data, _: {"count": len(data["upstream"])},
                         lambda *_: ("check",), consumes_observation_set=True, upstream_domain="inventory")
        joined = run_module(consume, "", {}, parent=self.sources, record=self.receipts.append)
        self.assertEqual(joined.output, {"count": 3})
        tail = Module("result", "1", (), lambda data, _: data["upstream"], lambda *_: ("result",))
        last = run_module(tail, "", {}, parent=joined, record=self.receipts.append)
        self.assertEqual(last.receipt["contract"], CONTRACT)
        verify_receipt_chain([*self.sources.receipts(), joined.receipt, last.receipt], last.receipt_id)

    def test_invalid_shapes_extra_fields_duplicate_ids_and_changed_ancestors(self):
        packet = self.sources.to_dict()
        a, b = packet["observations"]
        for changes in ({"contract": "other"}, {"extra": True}, {"observations": [a]},
                        {"observations": [a, a]}, {"observations": [a, dict(b, parents=[])]},
                        {"observations": [a, dict(b, observation=dict(b["observation"], raw="leaked"))]}):
            with self.subTest(fields=changes.keys()), self.assertRaises(ValueError):
                ObservationSet.from_dict(dict(packet, **changes))
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            ObservationSet((projected("a", "First."), projected("a", "Other.")))
        with self.assertRaises(ValueError):
            self.sources.checked_observations("different")
        for policy in ({}, {"consumes_observation": True}, {"consumes_observation_set": True,
                                                             "upstream_domain": "different"}):
            module = Module("review", "1", (), lambda *_: self.fail("Unexpected execution"), lambda *_: (), **policy)
            with self.assertRaises(ValueError):
                run_module(module, "", {}, record=self.receipts.append, parent=self.sources)
            self.assertEqual(self.receipts[-1]["phase"], "input")
        self.sources.observations[1].parents[0]["status"] = "rejected"
        provider = RecordingProvider([])
        with self.assertRaises(ValueError):
            self.plan(provider)
        self.assertEqual(provider.calls, 0)

    def test_unlinked_duplicate_missing_and_reordered_parents_fail_closed(self):
        provider = RecordingProvider([])
        cite_all(provider.payloads[-1], self.sources.checked_observations())
        result = self.plan(provider)
        root, a, b = self.sources.receipts()
        tip = self.receipts[-1]
        for chain in ([a, b], [root, a], [root, b], [root, a, b, a], [a, root, b],
                      [root, a, b, projected("c", "Independent.").receipt]):
            with self.assertRaises(ValueError):
                verify_receipt_chain([*chain, tip], fingerprint(tip))
        ids = tip["parent_ids"]
        for change in ({"parent_ids": ids[::-1]}, {"parent_ids": ids[:1]}, {"parent_ids": ids * 2},
                       {"parent_ids": "bad"}, {"parent_id": None}, {"parent_ids": [ids[0], {}]},
                       {"version": "1"}, {"contract": CONTRACT}, {"evidence_ids": tip["evidence_ids"][:-1]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.replay(result, **change)
        data = result["source_observations"]
        for change in ({"source_observation": data[0]}, {"source_observations": data[::-1]},
                       {"planning_generation_version": "palamedes-planning-generation/1"},
                       {"source_observations": [data[0], dict(data[1], statement="changed")]},
                       {"source_observations": None}, {"source_observations": [data[0]]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.replay(dict(result, **change))

    def test_review_does_not_receive_sources_and_revision_repairs_missing_citation(self):
        steps = [{"text": "criteria"}, {"Decision Gate": "test constraints"}, {"text": "group"},
                 {"text": "refine"}, {"text": "missing"}, {"pass": True, "issues": []},
                 {"text": "Apply the Decision Gate"}, {"pass": True, "issues": []}]
        provider = RecordingProvider(steps)
        sources = self.sources.checked_observations()
        cite_all(provider.payloads[-2], sources[:1])
        cite_all(provider.payloads[-1], sources)
        generation = self.plan(provider, expert_depth=4, max_calls=10)
        self.assertEqual(provider.calls, 10)
        self.assertEqual(generation["expert_review"]["selected"], "D7")
        for payload in provider.inputs[:-2]:
            self.assertNotIn("source_observations", payload)
            for item in sources:
                self.assertNotIn(item["statement"], str(payload))
        for payload in provider.inputs[-2:]:
            self.assertEqual(payload["source_observations"], sources)
            self.assertNotIn("source_observation", payload)
        self.assertNotIn("original-path", str(provider.inputs))
        self.assertIn("exactly once", str(provider.inputs[-1]["deterministic_validation_errors"]))
        self.assertFalse(generation["draft_validation"]["valid"])
        self.assertTrue(self.replay(generation)["valid"])
        self.assertEqual(provider.calls, 10)

    def test_missing_duplicate_merged_modified_and_decided_citations(self):
        sources = self.sources.checked_observations()
        brief = direction_brief("test")
        cite_all(brief, sources)
        first, second = brief["knowledge_ledger"]
        for ledger in ([first], [first, dict(first, item_id="duplicate")],
                       [first, second, dict(first, item_id="duplicate")],
                       [first, dict(second, evidence_ids=["a", "b"])],
                       [first, dict(second, evidence_ids=[{}])], [first, dict(second, status="decided")],
                       [first, dict(second, statement="The difference was 5 tonnes.")],
                       [first, dict(second, evidence_ids=["unknown"])]):
            provider = RecordingProvider([])
            provider.payloads[-1]["knowledge_ledger"] = deepcopy(ledger)
            with self.subTest(ledger=ledger), self.assertRaisesRegex(ValueError, "knowledge_ledger"):
                self.plan(provider)
            self.assertEqual(self.receipts[-1]["status"], "rejected")
        for malformed in ([], "bad", sources[:1], [sources[0], sources[0]], [[], {}]):
            report = validate_scale_adaptive_planning_brief(brief, source_observations=malformed)
            self.assertFalse(report["valid"])
        self.assertFalse(validate_scale_adaptive_planning_brief(
            brief, source_observations=sources, source_observation=sources[0])["valid"])

    def test_count_per_field_and_utf8_limits_precede_all_model_calls(self):
        for count, text in [(LANE_CAPS["knowledge"] + 1, "Small."), (2, "a" * (MAX_TEXT_CHARS + 1)),
                            (LANE_CAPS["knowledge"], "값" * MAX_TEXT_CHARS)]:
            self.sources = ObservationSet(tuple(projected(str(n), text) for n in range(count)))
            provider = RecordingProvider([])
            with self.assertRaisesRegex(ValueError, "limit|Too many"):
                self.plan(provider, expert_depth=4)
            self.assertEqual(provider.calls, 0)
