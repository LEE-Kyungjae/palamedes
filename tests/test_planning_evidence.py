"""Bound observations and offline planning replay."""

import json
import unittest
from copy import deepcopy

from palamedes_evidence_bundle import MAX_TEXT_CHARS
from palamedes_mission import validate_scale_adaptive_planning_brief
from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, verify_planning_generation
from palamedes_sdk.modules import Module, Observation, Outcome, run_module, verify_receipt_chain
from test_expert_prompt import RecordingProvider
from test_palamedes_planning_brief import direction_brief


def local_observation(statement="Inventory was 100 tonnes.", *, fields=("id", "note")):
    """A host with its own field names and private metadata."""
    module = Module(
        "inventory", "1", (),
        lambda inputs, guidance: dict(id="inv-1", note=statement, internal="private-path"),
        lambda inputs, result: ("inv-1",),
        observation_fields=fields,
    )
    return run_module(module, "", {}, record=lambda _: None)


def cite(brief, observation):
    brief["knowledge_ledger"][0].update(status="observed", statement=observation["statement"],
                                        evidence_ids=[observation["evidence_id"]])


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.parent = local_observation()
        self.observation = self.parent.checked_observation()
        self.mission = {"mission": "승인 조건", "contract_fingerprint": "host-contract"}
        self.records = []

    def plan(self, provider, **kwargs):
        return generate_planning_brief(self.mission, provider, evidence=self.parent,
                                       planning_stage="direction", record=self.records.append, **kwargs)

    def replay(self, generation, **kwargs):
        receipt = self.records[-1]
        return verify_planning_generation(generation, receipt, fingerprint(receipt),
                                          parents=[self.parent.receipt], **kwargs)

    def test_only_authorized_fields_enter_planning_and_never_prompt_refinement(self):
        steps = [{"text": "criteria"}, {"Decision Gate": "test constraints"},
                 {"text": "missing"}, {"pass": True, "issues": []},
                 {"text": "Apply the Decision Gate"}, {"pass": True, "issues": []}]
        provider = RecordingProvider(steps)
        cite(provider.payloads[-1], self.observation)
        generation = self.plan(provider, expert_depth=2)
        for payload in provider.inputs[:-2]:
            self.assertNotIn("source_observation", payload)
            self.assertNotIn(self.observation["statement"], str(payload))
        for payload in provider.inputs[-2:]:
            self.assertEqual(payload["source_observation"], self.observation)
        self.assertNotIn("private-path", str([provider.inputs, generation]))
        self.assertNotIn(self.observation["statement"], str([self.records, self.parent.receipt]))
        self.assertEqual(self.records[-1]["parent_id"], self.parent.receipt_id)
        self.assertEqual(self.records[-1]["evidence_ids"][-1], "inv-1")
        self.assertEqual(provider.inputs[-1]["deterministic_validation_errors"],
                         generation["draft_validation"]["errors"])
        self.assertFalse(generation["draft_validation"]["valid"])
        report = self.replay(json.loads(json.dumps(generation)), mission_record=self.mission)
        self.assertEqual(report["call_count"], 8)
        self.assertTrue(report["mission_checked"])
        self.assertTrue(report["valid"])

    def test_wrong_statements_unknown_ids_and_decisions_cannot_pass_revision(self):
        for replace in [
            {"statement": "Inventory was 101 tonnes."}, {"evidence_ids": ["unknown"]},
            {"evidence_ids": ["inv-1", "other"]}, {"evidence_ids": []}, {"status": "decided"},
            {"status": "assumed"}, {"status": "unresolved"}, {"status": ["observed"]},
        ]:
            with self.subTest(change=replace):
                provider = RecordingProvider([])
                for brief in provider.payloads:
                    cite(brief, self.observation)
                    brief["knowledge_ledger"][0].update(replace)
                with self.assertRaisesRegex(ValueError, "knowledge_ledger"):
                    self.plan(provider)
                self.assertTrue(provider.inputs[-1]["deterministic_validation_errors"])
                self.assertEqual(self.records[-1]["status"], "rejected")
                self.assertNotIn("output_id", self.records[-1])

    def test_duplicate_citations_and_other_claims(self):
        for status in ["observed", "decided", "assumed", "unresolved"]:
            with self.subTest(status=status):
                brief = direction_brief("final")
                cite(brief, self.observation)
                ledger = brief["knowledge_ledger"]
                ledger.append(dict(ledger[0], item_id="extra", status=status))
                report = validate_scale_adaptive_planning_brief(brief, source_observation=self.observation)
                self.assertFalse(report["valid"])
                ledger[-1].update(statement="Verify next release", evidence_ids=[], status="unresolved")
                report = validate_scale_adaptive_planning_brief(brief, source_observation=self.observation)
                self.assertTrue(report["valid"], report)

    def test_require_declared_verified_fields_and_bounded_text_before_calls(self):
        with self.assertRaisesRegex(ValueError, "verified identifier"):
            local_observation(fields=("note", "id"))
        with self.assertRaisesRegex(ValueError, "fields"):
            local_observation(fields=("id", "id"))
        changed = local_observation()
        changed.output["note"] = "modified"
        mismatched = local_observation()
        mismatched.receipt["observation_id"] = "not-the-observation"
        mismatched = Outcome(mismatched.receipt, mismatched.output, fingerprint(mismatched.receipt))
        for parent in (changed, mismatched, local_observation(fields=None),
                       local_observation("x" * (MAX_TEXT_CHARS + 1)), {}):
            self.parent = parent
            provider = RecordingProvider([])
            with self.assertRaises(ValueError):
                self.plan(provider)
            self.assertEqual(provider.calls, 0)
            self.assertEqual(self.records[-1]["status"], "rejected")

    def test_export_contains_no_private_output_and_cannot_replace_a_full_outcome(self):
        packet = self.parent.export_observation()
        self.assertNotIn("private-path", json.dumps(packet))
        restored = Observation.from_dict(json.loads(json.dumps(packet)))
        self.assertEqual(restored.checked_observation("inventory"), self.observation)
        with self.assertRaises(ValueError):
            restored.checked_observation("wrong-domain")
        packet["observation"]["statement"] = "changed"
        self.assertEqual(restored.checked_observation(), self.observation)
        with self.assertRaises(ValueError):
            Observation.from_dict(packet)
        module = Module("other", "1", (), lambda *_: self.fail("must not execute"), lambda *_: ("id",))
        with self.assertRaisesRegex(ValueError, "upstream outcome"):
            run_module(module, "", {}, parent=restored, record=self.records.append)
        self.assertEqual(self.records[-1]["phase"], "input")

    def test_export_rejects_extra_data_incomplete_chains_and_modified_sources(self):
        for key, value in [("output", {"private": True}), ("parents", [self.parent.receipt]),
                           ("receipt_id", ""), ("observation", dict(self.observation, more="other"))]:
            with self.subTest(field=key):
                packet = self.parent.export_observation()
                packet[key] = value
                with self.assertRaises(ValueError):
                    Observation.from_dict(packet)
        restored = Observation.from_dict(self.parent.export_observation())
        restored.receipt["domain"] = "other"
        with self.assertRaises(ValueError):
            restored.to_dict()
        self.parent.output["internal"] = "changed"
        with self.assertRaises(ValueError):
            self.parent.export_observation()

    def test_replay_binds_mission_body_even_if_host_fingerprint_is_unchanged(self):
        provider = RecordingProvider([])
        cite(provider.payloads[-1], self.observation)
        generation = self.plan(provider)
        with self.assertRaisesRegex(ValueError, "Mission record"):
            self.replay(generation, mission_record=dict(self.mission, mission="changed"))
        receipt = self.records[-1]
        for chain in ([], [receipt], [receipt, self.parent.receipt], [None, receipt]):
            with self.assertRaises(ValueError):
                verify_receipt_chain(chain, fingerprint(receipt))
        with self.assertRaisesRegex(ValueError, "ID mismatch"):
            verify_receipt_chain([self.parent.receipt, receipt], "wrong")

    def test_replay_recomputes_validation_usage_and_guidance(self):
        steps = [{"text": "criteria"}, {"Decision Gate": "review constraints"},
                 {"text": "Check the Decision Gate"}, {"pass": True, "issues": []}]
        provider = RecordingProvider(steps)
        cite(provider.payloads[-1], self.observation)
        generation = self.plan(provider, expert_depth=2)
        self.assertTrue(self.replay(generation)["valid"])
        for path, value in [
            (("draft_validation", "valid"), True), (("final_validation", "valid"), False),
            (("source_observation", "statement"), "changed"), (("planning_brief", "outcome"), "other"),
            (("expert_stages", "D6"), {"pass": False, "issues": ["unresolved"]}),
            (("expert_prompt", "reviewed_prompt"), "other"), (("expert_prompt", "domain"), "other"),
            (("call_count",), 2), (("provider_usage",), []), (("execution_authority_issued",), True),
        ]:
            with self.subTest(path=path):
                edited = deepcopy(generation)
                (edited if len(path) == 1 else edited[path[0]])[path[-1]] = value
                # Simulate a buggy host that recorded a consistent digest for an invalid result.
                self.records[-1]["output_id"] = fingerprint(edited)
                with self.assertRaises(ValueError):
                    self.replay(edited)

    def test_review_trace_links_parameters_coverage_and_responses_at_every_depth(self):
        for depth in (2, 3, 4):
            for repair in (False, True):
                with self.subTest(depth=depth, repair=repair):
                    steps = [{"text": "criteria"}, {"Decision Gate": "review constraints"}]
                    steps += [{"text": "group"}, {"text": "refine"}][:depth - 2]
                    if repair:
                        steps += [{"text": "missing"}, {"pass": True, "issues": []}]
                    steps += [{"text": "Use the Decision Gate"}, {"pass": True, "issues": []}]
                    provider = RecordingProvider(steps)
                    cite(provider.payloads[-1], self.observation)
                    result = self.plan(provider, expert_depth=depth, max_calls=len(steps) + 2)
                    review = result["expert_review"]
                    self.assertEqual(review["selected"], "D7" if repair else "D5")
                    self.assertEqual(review["candidates"]["D5"]["missing_terms"],
                                     ["Decision Gate"] if repair else [])
                    self.assertEqual(len(review["calls"]), len(steps))
                    self.assertEqual(len(review["calls"]) + 2, len(result["provider_usage"]))
                    self.assertNotIn(self.mission["mission"], json.dumps(review, ensure_ascii=False))
                    for entry, payload in zip(review["calls"], provider.inputs):
                        inputs = dict(payload)
                        self.assertEqual(review["request_id"], fingerprint(inputs.pop("original")))
                        self.assertEqual(entry["stage"], inputs.pop("stage"))
                        self.assertEqual(entry["parameters_id"], fingerprint(inputs))
                        self.assertEqual(entry["response_id"], fingerprint(result["expert_stages"][entry["stage"]]))
                    self.assertTrue(self.replay(result, mission_record=self.mission)["valid"])
                    self.assertFalse(self.replay(result)["mission_checked"])
                    self.assertEqual(provider.calls, len(steps) + 2)

    def test_review_drift_is_detected_when_host_records_a_new_output_digest(self):
        steps = [{"text": "criteria"}, {"Decision Gate": "review constraints"},
                 {"text": "Use a Decision Gate"}, {"pass": True, "issues": []}]
        provider = RecordingProvider(steps)
        cite(provider.payloads[-1], self.observation)
        result = self.plan(provider, expert_depth=2)
        for path, value in [
            (("expert_stages", "D1", "text"), "new criteria"),
            (("expert_stages", "D2", "Decision Gate"), "different meaning"),
            (("expert_review", "request_id"), fingerprint("other mission")),
            (("expert_review", "selected"), "D7"),
            (("expert_review", "depth"), 0),
            (("expert_review", "calls", 2, "parameters_id"), "wrong"),
            (("expert_review", "calls", 2, "response_id"), "wrong"),
            (("expert_review", "candidates", "D5", "missing_terms"), ["Decision Gate"]),
            (("expert_review",), None), (("provider_usage", 1, "input_tokens"), 999),
        ]:
            with self.subTest(path=path):
                edited = deepcopy(result)
                entry = edited
                for key in path[:-1]:
                    entry = entry[key]
                entry[path[-1]] = value
                self.records[-1]["output_id"] = fingerprint(edited)
                with self.assertRaises(ValueError):
                    self.replay(edited, mission_record=self.mission)

    def test_module_version_one_uses_its_original_review_contract(self):
        steps = [{"text": "criteria"}, {"Decision Gate": "review constraints"},
                 {"text": "Use a Decision Gate"}, {"pass": True, "issues": []}]
        provider = RecordingProvider(steps)
        cite(provider.payloads[-1], self.observation)
        result = self.plan(provider, expert_depth=2)
        self.records[-1]["version"] = "1"
        with self.assertRaisesRegex(ValueError, "legacy"):
            self.replay(result)
        del result["expert_review"], result["provider_usage_id"]
        self.records[-1]["output_id"] = fingerprint(result)
        self.assertTrue(self.replay(result, mission_record=self.mission)["valid"])
        self.records[-1]["version"] = "3"
        with self.assertRaisesRegex(ValueError, "version"):
            self.replay(result)

    def test_bad_draft_fields_reach_revision_instead_of_crashing_the_validator(self):
        provider = RecordingProvider([])
        draft = provider.payloads[0]
        draft.update(plan_scale=[], components=[{"component_id": [], "requires": [{}], "provides": None,
                                                "maturity": []}],
                     effects=[{"reversibility": {}}], phases=[{"phase_id": []}])
        draft["resolution_basis"]["uncertainty"] = {}
        draft["knowledge_ledger"][0].update(item_id=[], status={}, evidence_ids=[{}])
        validation = validate_scale_adaptive_planning_brief(draft)
        self.assertIn("components[0].requires", str(validation["errors"]))
        cite(provider.payloads[-1], self.observation)
        result = self.plan(provider)
        self.assertTrue(result["final_validation"]["valid"])
        errors = provider.inputs[-1]["deterministic_validation_errors"]
        self.assertIn("plan_scale", str(errors))
        self.assertIn("knowledge_ledger[0].status", str(errors))


if __name__ == "__main__":
    unittest.main()
