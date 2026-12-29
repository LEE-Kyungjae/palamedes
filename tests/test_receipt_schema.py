"""A host may annotate its own records, but a shared receipt has a fixed shape."""

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, verify_planning_generation
from palamedes_sdk.modules import (
    Module, Observation, ObservationSet, Outcome, run_module, verify_receipt_chain,
)
from palamedes_sdk.quant_research import quant_comparison_input
from test_expert_prompt import RecordingProvider
from test_observation_set import cite_all, example_set
from test_planning_evidence import local_observation
from test_quant_handoff import cli, inventory


def saved(outcome, receipt):
    """Model a new host record with an internally consistent ID."""
    return Outcome(receipt, outcome.output, fingerprint(receipt))


class ReceiptSchemaTests(unittest.TestCase):
    def test_required_fields_and_optional_labels_are_checked_before_export(self):
        source = local_observation()
        allowed = dict(source.receipt, terms=["Time Series Cross-Validation", "원본 검증"],
                       module_prompt_id=fingerprint("review"), input_checks=["raw.bytes", "row_v1", "field-agreement"])
        valid = saved(source, allowed)
        packet = valid.export_observation()
        self.assertEqual(Observation.from_dict(json.loads(json.dumps(packet))).to_dict(), packet)
        self.assertNotIn("private-path", json.dumps(packet))
        for key in source.receipt:
            missing = dict(allowed)
            del missing[key]
            with self.subTest(missing=key), self.assertRaises(ValueError):
                saved(source, missing).export_observation()
        bad = {
            "terms": [None, "term", [""], [False], [["name"]], [{"debug": "private-token"}], ["a", " "]],
            "input_checks": [None, [], [1], ["a", "a"], ["private/path"], ["A"], ["a "]],
            "observation_fields": [None, "note", [], ["id"], ["id", "id"], ["id", " "], ["id", {}]],
            "note": [None, {}, "private-token"],
            "error_type": ["PrivateError"],
            "phase": ["execute"],
        }
        for key in ("input_id", "request_id", "guidance_id", "output_id", "module_prompt_id", "observation_id"):
            bad[key] = [None, False, 42, "private-token", "a" * 63, "G" * 64, "f" * 65, "F" * 64]
        for key, values in bad.items():
            for value in values:
                malformed = saved(source, {**allowed, key: value})
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    malformed.checked_output()
                with self.subTest(chain=key, value=value), self.assertRaises(ValueError):
                    verify_receipt_chain([malformed.receipt], malformed.receipt_id)

    def test_changed_projection_cannot_reach_a_consumer_of_full_outputs(self):
        parent = local_observation()
        changed = dict(parent.output, note="substituted")
        receipt = dict(parent.receipt, output_id=fingerprint(changed))
        result = Outcome(receipt, changed, fingerprint(receipt))
        records = []
        consumer = Module("consumer", "1", (), self.fail, self.fail, upstream_domain="inventory")
        with self.assertRaisesRegex(ValueError, "Observation fingerprint"):
            run_module(consumer, "test", {}, parent=result, record=records.append)
        self.assertEqual((records[0]["phase"], records[0]["status"]), ("input", "rejected"))
        self.assertNotIn("substituted", json.dumps(records))

    def test_annotation_on_a_source_cannot_reach_quant_or_planning(self):
        host = inventory()
        for changes in (dict(host_note="private-token"), dict(terms=[{"private": True}]),
                        dict(input_checks=["private/path"]), dict(request_id="private-token"),
                        dict(module_prompt_id="private-token"), dict(observation_fields=["id", "note"])):
            with self.subTest(changes=changes):
                ancestor = {**host.base.collection_receipt, **changes}
                original = host.base.evidence
                result = saved(original, dict(original.receipt, parent_id=fingerprint(ancestor)))
                sample = replace(host.base, evidence=result, collection_receipt=ancestor)
                with self.assertRaises(ValueError):
                    quant_comparison_input([sample, host.latest], **host.query)
                with self.assertRaises(ValueError):
                    result.export_observation(parents=[ancestor])
                incoming = Observation(original.checked_observation(), result.receipt, result.receipt_id, (ancestor,))
                provider = RecordingProvider([])
                with self.assertRaises(ValueError):
                    generate_planning_brief({"mission": "Check inventory"}, provider, planning_stage="direction",
                                             evidence=incoming)
                self.assertEqual(provider.calls, 0)

    def test_joined_projections_and_offline_verification_check_every_receipt(self):
        sources = example_set()
        mission = {"mission": "Check inventory"}
        provider, records = RecordingProvider([]), []
        cite_all(provider.payloads[-1], sources.checked_observations())
        generation = generate_planning_brief(mission, provider, evidence=sources, planning_stage="direction",
                                             record=records.append)
        joined, = records
        parents = sources.receipts()
        report = verify_planning_generation(generation, joined, fingerprint(joined), parents=parents,
                                            mission_record=mission)
        self.assertTrue(report["valid"])
        for change in (dict(parent_ids=["private-token", joined["parent_ids"][1]]),
                       dict(parent_id=None), dict(terms=[{"note": "private-token"}]),
                       dict(internal="private-token"), dict(input_checks=[None])):
            receipt = dict(joined, **change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                Outcome(receipt, generation, fingerprint(receipt)).checked_output()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            brief, summary, pair = (root / name for name in ("plan.json", "summary.json", "pair.json"))
            brief.write_text(json.dumps(generation), encoding="utf-8")
            pair.write_text(json.dumps(sources.to_dict()), encoding="utf-8")
            summary.write_text(json.dumps(dict(receipt=joined, parents=parents, receipt_id=fingerprint(joined))),
                               encoding="utf-8")
            verify = ["planning-verify", "--generation", brief, "--receipt", summary, "--evidence", pair]
            self.assertTrue(cli(root, *verify)["evidence_checked"])
            damaged = deepcopy(sources.to_dict())
            second = damaged["observations"][1]
            second["receipt"].update(host_debug={"note": "private-token"})
            second["receipt_id"] = fingerprint(second["receipt"])
            with self.assertRaises(ValueError):
                ObservationSet.from_dict(damaged)
            pair.write_text(json.dumps(damaged), encoding="utf-8")
            self.assertIn("receipt chain", cli(root, *verify, success=False))
            self.assertEqual(set(root.iterdir()), {brief, summary, pair})
