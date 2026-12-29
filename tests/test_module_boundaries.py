"""Regressions for module handoffs, planning claims and source provenance."""

import json
import unittest
from copy import deepcopy
from types import SimpleNamespace

from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief
from palamedes_sdk.modules import Module, Outcome, run_module
from test_expert_prompt import RecordingProvider
import test_module_contract


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.receipts = []

        def execute(inputs, guidance):
            self.calls.append(inputs)
            return {"answer": 42}

        self.source = Module("source", "1", (), execute, lambda *_: ("source-evidence",))
        self.consumer = Module("sink", "1", (), execute, lambda *_: ("sink-evidence",),
                               upstream_domain="source")

    def run_source(self):
        return run_module(self.source, "original", {}, record=self.receipts.append)

    def consume(self, parent, **inputs):
        return run_module(self.consumer, "downstream", inputs, parent=parent, record=self.receipts.append)

    def test_tampered_receipts_are_rejected_before_invocation(self):
        for key, value in (("evidence_ids", []), ("contract", "other"), ("execution_authority_issued", True),
                           ("version", "2"), ("input_id", "different"), ("terms", ["not used"])):
            with self.subTest(field=key):
                parent = self.run_source()
                parent.receipt[key] = value
                before = len(self.calls)
                with self.assertRaisesRegex(ValueError, "upstream"):
                    self.consume(parent)
                self.assertEqual(len(self.calls), before)
                self.assertEqual(self.receipts[-1]["status"], "rejected")
                self.assertEqual(self.receipts[-1]["phase"], "input")
                self.assertNotIn("output_id", self.receipts[-1])

    def test_parent_output_and_record_are_bound_to_original_handoff(self):
        parent = self.run_source()
        self.assertEqual(parent.receipt_id, fingerprint(self.receipts[0]))
        downstream = self.consume(parent)
        self.assertEqual(downstream.receipt["parent_id"], parent.receipt_id)
        self.assertEqual(self.calls[-1]["upstream"], parent.output)
        self.assertNotIn("original", json.dumps(self.receipts))
        parent.output["answer"] = 41
        parent.receipt["output_id"] = fingerprint(parent.output)
        with self.assertRaisesRegex(ValueError, "upstream"):
            self.consume(parent)
        with self.assertRaisesRegex(ValueError, "upstream"):
            self.consume(Outcome(parent.receipt, parent.output))

    def test_untrusted_input_never_becomes_execution_evidence(self):
        for values in ({"upstream": {"answer": 1}}, {"bad": float("nan")}, {"bad": {1: "value"}}):
            with self.subTest(values=values):
                parent = self.run_source()
                before = len(self.calls)
                with self.assertRaises(ValueError):
                    self.consume(parent, **values)
                self.assertEqual(self.receipts[-1]["phase"], "input")
                self.assertEqual(len(self.calls), before)
        self.assertNotIn("answer", json.dumps(self.receipts))

    def test_output_snapshot_survives_host_mutation(self):
        returned = {"items": ["a"]}
        source = Module("source", "1", (), lambda *_: returned, lambda *_: ("id",))
        result = run_module(source, "example", {}, record=lambda receipt: returned.clear())
        self.assertEqual(result.output, {"items": ["a"]})
        self.assertEqual(result.receipt["output_id"], fingerprint(result.output))

    def test_reject_non_json_or_non_advisory_output(self):
        for output in ({"x": float("inf")}, {"execution_authority_issued": 0},
                       {"execution_authority_issued": True}, {"x": object()}):
            source = Module("source", "1", (), lambda *_: output, lambda *_: ("id",))
            with self.assertRaises(ValueError):
                run_module(source, "example", {}, record=self.receipts.append)
            self.assertEqual(self.receipts[-1]["phase"], "verify")

    def test_invalid_recorder_rejected_before_work(self):
        with self.assertRaises((ValueError, TypeError)):
            run_module(self.source, "example", {}, record=None)
        self.assertEqual(self.calls, [])


class PlanningClaimTests(unittest.TestCase):
    def test_claim_violations_reach_revision_and_are_bound_to_actual_draft(self):
        provider = RecordingProvider([])
        provider.payloads[0].update(execution_authority_issued=True, mission_semantics_preserved=False)
        result = generate_planning_brief({"mission": "Review a hypothesis"}, provider, planning_stage="direction")
        self.assertFalse(result["draft_validation"]["valid"])
        self.assertTrue(result["final_validation"]["valid"])
        self.assertEqual(provider.inputs[1]["deterministic_validation_errors"], result["draft_validation"]["errors"])
        for key in ("draft", "planning_brief"):
            brief = result[key]
            fields = {k: v for k, v in brief.items() if k not in {"planning_brief_id", "planning_brief_fingerprint"}}
            self.assertEqual(brief["planning_brief_fingerprint"], fingerprint(fields))

    def test_final_claims_cannot_be_repaired_by_overwriting_them(self):
        for key in ("execution_authority_issued", "mission_semantics_preserved"):
            for value in (None, key == "execution_authority_issued"):
                provider = RecordingProvider([])
                if value is None:
                    del provider.payloads[-1][key]
                else:
                    provider.payloads[-1][key] = value
                records = []
                with self.assertRaisesRegex(ValueError, "failed deterministic validation"):
                    generate_planning_brief({"mission": "test"}, provider, planning_stage="direction",
                                            record=records.append)
                self.assertEqual(records[0]["status"], "rejected")
                self.assertNotIn("output_id", records[0])


class SourceLinkCases:
    """Run these same cases with both the test double and the two real host adapters."""

    def test_provenance_fields_from_collector(self):
        self.row["_source_capture_id"] = self.row.pop("source_capture_id")
        self.row["_source_id"] = self.capture["source_id"]
        self.row["_run_id"] = self.capture["run_id"] = "run-1"
        original = deepcopy(self.row)
        result = self.convert()
        self.assertEqual(result.output["raw_capture_id"], self.row["_source_capture_id"])
        self.assertEqual(result.output["metadata"]["crawl_run_id"], "run-1")
        self.assertEqual(self.row, original)

    def test_disagreements_between_sources_are_not_silent(self):
        for obj, key in [(self.row, "_source_capture_id"), (self.row, "_source_id"),
                         (self.artifact, "source_id"), (self.capture, "_source_id"),
                         (self.capture["artifact_manifest"][0], "checksum"),
                         (self.capture["artifact_manifest"][0], "source_capture_id")]:
            obj[key] = "wrong"
            with self.subTest(field=key, obj=obj):
                with self.assertRaises(ValueError):
                    self.convert()
                self.assertEqual(self.records[-1]["status"], "rejected")
            del obj[key]

    def test_adapter_cannot_change_the_observation(self):
        original = self.from_capture
        self.row.update(currency="EUR", revision="revised", value=1, citation_anchor="row-5")
        self.capture.update(license_policy="internal")
        for field, other in [("unit", "kg"), ("currency", "USD"), ("value", True),
                             ("revision", "r2"), ("license_policy", "unknown"), ("citation_anchor", "row-6")]:
            def altered(*args, **kwargs):
                payload = original(*args, **kwargs).to_dict()
                payload[field] = other
                return SimpleNamespace(to_dict=lambda: payload)

            with self.subTest(field=field):
                self.from_capture = altered
                with self.assertRaises(ValueError):
                    self.convert()
                self.assertEqual(self.records[-1]["phase"], "verify")
        self.from_capture = original
        self.assertEqual(self.convert().output["unit"], "tonne")

    def test_no_silent_manifest_mismatch_or_ambiguous_link(self):
        manifest = self.capture["artifact_manifest"]
        for candidate in ([{"storage_uri": "local://different"}], [*manifest, *manifest],
                          [{"storage_uri": self.artifact["storage_uri"], "checksum": "conflict"}]):
            with self.subTest(manifest=candidate):
                self.capture["artifact_manifest"] = candidate
                with self.assertRaises(ValueError):
                    self.convert()
                self.assertEqual(self.records[-1]["domain"], "collection")

    def test_host_link_report_must_refer_to_the_inputs(self):
        verify = self.verify_link

        def mismatched(**kwargs):
            return dict(verify(**kwargs), sample_capture_id="different")

        self.verify_link = mismatched
        with self.assertRaises(ValueError):
            self.convert()
        self.assertEqual(self.records[-1]["domain"], "collection")
        self.assertEqual(len(self.records), 1)


class SourceLinkTests(SourceLinkCases, unittest.TestCase):
    setUp = test_module_contract.CaptureTests.setUp
    convert = test_module_contract.CaptureTests.convert
    verify_link = staticmethod(test_module_contract.CaptureTests.verify_link)
    from_capture = staticmethod(test_module_contract.CaptureTests.from_capture)
