"""Regressions for module handoffs, planning claims and source provenance."""

import json
import unittest
from copy import deepcopy
from types import SimpleNamespace

from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief
from palamedes_sdk.evidence_modules import capture_to_quant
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

    def test_conversion_respects_the_full_capture_and_publication_instant(self):
        capture = "2026-01-03T00:05:00.123456789Z"
        self.capture["captured_at"] = capture
        self.cutoff = "2026-01-03T09:05:00.1234567890+09:00"
        self.assertEqual(self.convert().output["collected_at"], capture)
        self.from_capture = lambda *_a, **_k: self.fail("Unexpected investment conversion")
        for known, cutoff in (
            (capture, "2026-01-03T09:05:00.123456788+09:00"),
            ("2026-01-03T00:05:00.1234567891Z", capture),
            (capture, "2026-01-03T01:07:00+00:61"),
        ):
            with self.subTest(known=known, cutoff=cutoff):
                self.row["known_at"], self.cutoff = known, cutoff
                with self.assertRaises(ValueError):
                    self.convert()
                self.assertEqual(self.records[-1]["phase"], "input")
                self.assertEqual(self.records[-1]["status"], "rejected")

    def test_a_grant_is_valid_at_activation_and_not_at_expiration(self):
        self.capture["license_policy"] = "entitlement:fixture"
        before = "2026-01-04T00:00:00.000000001Z"
        start = "2026-01-04T00:00:00.000000002Z"
        end = "2026-01-04T00:00:00.000000003Z"
        grant = dict(entitlement_id="fixture", provider="demo", dataset_id="inventory",
                     permitted_purposes=["automated_research"], registered_at=before,
                     effective_at=start, expires_at=end)

        def convert(instant):
            use = dict(provider="demo", dataset_id="inventory", purpose="automated_research", as_of=instant)
            return capture_to_quant(self.capture, self.artifact, self.row, cutoff=self.cutoff,
                                    verify_link=self.verify_link, from_capture=self.from_capture,
                                    record=self.records.append, use=use, require_entitlement=lambda **_: grant)

        self.assertNotIn("observation_id", convert(start).receipt)
        self.from_capture = lambda *_a, **_k: self.fail("Unexpected investment conversion")
        for instant in (before, end):
            with self.subTest(instant=instant), self.assertRaises(PermissionError):
                convert(instant)

    def test_entitlement_checked_before_use_and_never_infers_permission_to_export(self):
        self.capture.update(license_policy="entitlement:fixture", provider="demo", dataset_id="inventory")
        grant = dict(entitlement_id="fixture", provider="demo", dataset_id="inventory",
                     permitted_purposes=["automated_research"], effective_at="2026-01-01T00:00:00Z",
                     registered_at="2026-01-04T00:00:00Z", expires_at="2026-02-01T00:00:00Z")
        use = dict(provider="demo", dataset_id="inventory", purpose="automated_research",
                   as_of="2026-01-04T00:00:00Z")
        calls = []

        def authorize(**scope):
            calls.append(scope)
            return grant

        def convert(**kwargs):
            return capture_to_quant(self.capture, self.artifact, self.row, cutoff=self.cutoff,
                                    verify_link=self.verify_link, from_capture=self.from_capture,
                                    record=self.records.append, **kwargs)

        verified = convert(use=use, require_entitlement=authorize)
        self.assertEqual(calls, [dict(use, entitlement_id="fixture")])
        self.assertEqual(verified.checked_output("quant")["license_policy"], "entitlement:fixture")
        self.assertNotIn("observation_id", verified.receipt)
        self.assertNotIn("registered_at", str(self.records))
        with self.assertRaises(ValueError):
            verified.export_observation(parents=self.records[:-1])
        provider = RecordingProvider([])
        with self.assertRaises(ValueError):
            generate_planning_brief({"mission": "Review inventory"}, provider, evidence=verified)
        self.assertFalse(provider.calls)
        self.from_capture = lambda *_args, **_kwargs: self.fail("Unauthorized investment conversion")
        for options in ({}, {"use": use}, {"require_entitlement": authorize}):
            with self.assertRaises(PermissionError):
                convert(**options)
        for change in ({"provider": "other"}, {"dataset_id": "other"}, {"purpose": "backtesting"},
                       {"as_of": "2026-01-03T23:59:59Z"}, {"as_of": grant["expires_at"]}):
            with self.subTest(change=change):
                with self.assertRaises(PermissionError):
                    convert(use=dict(use, **change), require_entitlement=authorize)
                self.assertEqual(self.records[-1]["phase"], "input")
                self.assertNotIn("output_id", self.records[-1])
        for invalid in (None, {}, dict(grant, entitlement_id="other"), dict(grant, permitted_purposes="all")):
            with self.assertRaises(PermissionError):
                convert(use=use, require_entitlement=lambda **kwargs: invalid)

    def test_differing_license_policy_on_row_cannot_hide_a_restriction(self):
        self.row["license_policy"] = "entitlement:fixture"
        with self.assertRaisesRegex(ValueError, "license_policy"):
            self.convert()
        self.capture["license_policy"] = self.row.pop("license_policy")
        self.artifact["license_policy"] = "unknown"
        with self.assertRaisesRegex(ValueError, "license_policy"):
            self.convert()
        self.assertEqual(self.records[-1]["domain"], "collection")

    def test_row_must_match_the_selected_artifact_before_conversion(self):
        self.capture.update(record_index=3, staging_location="s/one")
        self.artifact.update(record_index=3, metadata_key="raw_uri")
        self.capture["artifact_manifest"] = [deepcopy(self.artifact)]
        self.row.update(
            _record_index=3, _source_location={"record_index": 3},
            staging_collection="s", staging_id="one", raw_uri=self.artifact["storage_uri"],
            _source_artifacts=[deepcopy(self.artifact), {"storage_uri": "local://unrelated"}],
        )
        self.assertEqual(self.convert().output["subject"], "COPPER")
        self.from_capture = lambda *_args, **_kwargs: self.fail("Unexpected investment conversion")
        for field, value in [
            ("record_index", 4), ("_record_index", 0), ("_record_index", True),
            ("_source_location", {"record_index": 4}), ("source_location", []),
            ("staging_id", "two"), ("staging_location", "other/two"),
            ("_source_artifacts", []), ("source_artifacts", [self.artifact, self.artifact]),
            ("_source_artifacts", [dict(self.artifact, source_capture_id="other")]),
            ("_source_artifacts", [dict(self.artifact, checksum="other")]),
            ("_source_artifacts", [dict(self.artifact, record_index=4)]),
            ("_source_artifacts", [dict(self.artifact, metadata_key="image_uri")]),
            ("raw_uri", "local://wrong"), ("_raw_uri", "local://wrong"),
            ("checksum", "other"), ("raw_uri_checksum", "other"),
        ]:
            with self.subTest(field=field, value=value):
                original = deepcopy(self.row)
                self.row[field] = value
                with self.assertRaises(ValueError):
                    self.convert()
                self.assertEqual(self.records[-1]["domain"], "quant")
                self.assertEqual(self.records[-1]["phase"], "input")
                self.row = original

    def test_manifest_location_must_match_the_selected_capture_row(self):
        self.capture.update(record_index=0, staging_location="s/one")
        self.artifact.update(record_index=0)
        self.capture["artifact_manifest"] = [deepcopy(self.artifact)]
        self.assertEqual(self.convert().output["subject"], "COPPER")
        for key, value in (("record_index", 1), ("record_index", False), ("record_index", -1),
                           ("staging_location", "s/two"), ("source_location", {"record_index": 4})):
            with self.subTest(field=key, value=value):
                self.capture["artifact_manifest"] = [dict(self.artifact, **{key: value})]
                with self.assertRaises(ValueError):
                    self.convert()
                self.assertEqual(self.records[-1]["domain"], "collection")

    def test_unavailable_or_invalid_measurements_never_reach_the_investment_adapter(self):
        self.row["known_at"] = "2026-01-03T09:05:00+09:00"
        self.assertEqual(self.convert().output["value"], 100)
        self.from_capture = lambda *_args, **_kwargs: self.fail("Unexpected investment conversion")
        for key, value in (("known_at", "2026-01-03T00:05:01Z"), ("known_at", "2026-01-02T22:59:59Z"),
                           ("event_time", "2026-01-03T00:06:00Z"), ("event_time", "2026-01-03T00:00:00"),
                           ("value", {}), ("value", []), ("value", True), ("value", "  ")):
            with self.subTest(field=key, value=value):
                original = deepcopy(self.row)
                self.row[key] = value
                with self.assertRaises(ValueError):
                    self.convert()
                self.assertEqual(self.records[-1]["phase"], "input")
                self.row = original
        self.cutoff = "2026-01-03T00:04:59.999999Z"
        with self.assertRaisesRegex(ValueError, "cutoff"):
            self.convert()
        self.assertEqual(self.records[-1]["phase"], "input")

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
