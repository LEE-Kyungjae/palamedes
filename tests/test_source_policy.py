"""Check exact producer compatibility on live results, projections and offline replay."""

from dataclasses import replace
import json
import unittest
from unittest.mock import Mock

from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, verify_planning_generation
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.modules import Module, Observation, ObservationSet, Outcome, SourcePolicy, run_module
from palamedes_sdk.quant_research import metric_samples_from_ledger, quant_comparison_input, read_quant_input
import test_module_contract
from test_expert_prompt import RecordingProvider
from test_observation_set import cite_all
from test_planning_evidence import local_observation
from test_quant_handoff import inventory


def produce(domain, version, name, parent=None):
    module = Module(domain, version, (), lambda *_: {"key": name, "text": name, "secret": "private-path"},
                    lambda *_: (name,), observation_fields=("key", "text"))
    result = run_module(module, "test", {}, parent=parent, record=lambda _: None)
    parents = () if parent is None else (parent.receipt,)
    return Observation.from_dict(result.export_observation(parents=parents))


class SourcePolicyTests(unittest.TestCase):
    def setUp(self):
        self.policy = SourcePolicy((("inventory", "1"), ("returns", "yearly/2")))
        self.execute = Mock(return_value={"value": 1})
        self.check = Mock(return_value=True)
        self.consumer = Module("sink", "1", (), self.execute, lambda *_: ("id",),
                               check_input=self.check, source_policy=self.policy)
        self.records = []

    def test_invalid_configuration_cannot_silently_allow_any_version(self):
        for entries in (None, (), [], [("inventory", "1")], (["inventory", "1"],), ("ab",),
                        (("d",),), (("d", " "),), (("a ", "1"),), (("d", 1),), (("a", "1"),) * 2):
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                SourcePolicy(entries)
        with self.assertRaises(ValueError):
            replace(self.consumer, source_policy=False)
        with self.assertRaises(ValueError):
            replace(self.consumer, upstream_domain="inventory")

    def test_wrong_pair_stops_before_input_checks_and_execution(self):
        invalid = produce("inventory", "yearly/2", "bad")
        approved = produce("returns", "yearly/2", "ok")
        for parent, flags in (
            (None, {}),
            (local_observation(), {"source_policy": SourcePolicy((("inventory", "01"),))}),
            (invalid, {"consumes_observation": True}),
            (ObservationSet((approved, invalid)), {"consumes_observation_set": True}),
            (ObservationSet((invalid, approved)), {"consumes_observation_set": True}),
        ):
            with self.subTest(flags=flags), self.assertRaisesRegex(ValueError, "upstream"):
                run_module(replace(self.consumer, **flags), "test", {}, parent=parent, record=self.records.append)
            self.assertEqual((self.records[-1]["status"], self.records[-1]["phase"]), ("rejected", "input"))
        self.execute.assert_not_called()
        self.check.assert_not_called()
        self.assertNotIn("private-path", json.dumps(self.records))

    def test_policy_is_local_and_preserves_receipts_and_disclosure(self):
        parent = local_observation()
        for policy in (self.policy, None):
            consumer = replace(self.consumer, source_policy=policy)
            run_module(consumer, "test", {}, parent=parent, record=self.records.append)
            self.assertEqual(self.execute.call_args.args[0]["upstream"], parent.output)
        self.assertEqual(self.records[0], self.records[1])
        run_module(replace(self.consumer, consumes_observation=True), "test", {},
                   parent=parent, record=self.records.append)
        self.assertEqual(self.execute.call_args.args[0]["upstream"], parent.checked_observation())


class PlanningSourceTests(unittest.TestCase):
    def test_only_direct_sources_are_filtered_before_review_resume_and_replay(self):
        ancestor = local_observation()
        a = produce("warehouse", "1", "one", ancestor)
        b = produce("warehouse", "2", "two", ancestor)
        group = ObservationSet((a, b))
        partial = SourcePolicy((("warehouse", "1"), ("inventory", "1")))
        both = SourcePolicy((("warehouse", "1"), ("warehouse", "2")))
        mission = {"mission": "승인 조건을 검토해"}
        steps = [{"text": "criteria"}, {"Decision Gate": "test constraints"},
                 {"text": "Apply the Decision Gate"}, {"pass": True, "issues": []}]
        receipts, saved = [], []

        def plan(provider, policy, checkpoint=None):
            cite_all(provider.payloads[-1], group.checked_observations())
            return generate_planning_brief(mission, provider, planning_stage="direction", expert_depth=2,
                                           evidence=group, source_policy=policy, max_calls=6,
                                           resume_review=checkpoint, review_checkpoint=saved.append,
                                           record=receipts.append)

        provider = RecordingProvider(steps)
        generation = plan(provider, both)
        self.assertEqual((provider.calls, len(saved)), (6, 4))
        self.assertNotIn("warehouse", json.dumps(provider.inputs))
        self.assertNotIn("private-path", json.dumps(provider.inputs))
        receipt = receipts[0]

        def replay(policy):
            return verify_planning_generation(generation, receipt, fingerprint(receipt), parents=group.receipts(),
                                              mission_record=mission, source_policy=policy)

        self.assertTrue(replay(both)["source_policy_checked"])
        self.assertNotIn("source_policy_checked", replay(None))
        for policy in (partial, False):
            with self.assertRaises(ValueError):
                replay(policy)
        stopped = RecordingProvider([])
        with self.assertRaisesRegex(ValueError, "upstream"):
            plan(stopped, partial, saved[-1])
        self.assertEqual((stopped.calls, len(saved), receipts[-1]["phase"]), (0, 4, "input"))
        resumed = RecordingProvider([])
        self.assertEqual(plan(resumed, both, saved[-1])["review_resume"]["reused_calls"], 4)
        self.assertEqual(resumed.calls, 2)

    def test_policy_requires_at_least_one_observation(self):
        provider = RecordingProvider([])
        mission = {"mission": "기획"}
        policy = SourcePolicy((("inventory", "1"),))
        with self.assertRaisesRegex(ValueError, "upstream"):
            generate_planning_brief(mission, provider, source_policy=policy)
        self.assertEqual(provider.calls, 0)
        records = []
        output = generate_planning_brief(mission, provider, planning_stage="direction", record=records.append)
        with self.assertRaisesRegex(ValueError, "upstream"):
            verify_planning_generation(output, records[0], fingerprint(records[0]), source_policy=policy)


class CompatibleQuantTests(unittest.TestCase):
    def test_changed_collection_version_stops_before_the_adapter(self):
        capture = test_module_contract.CaptureTests()
        capture.setUp()
        records = []
        producer = replace(collection_module(capture.verify_link), version="future/1")
        data = dict(capture=capture.capture, artifact=capture.artifact)
        parent = run_module(producer, "collect", data, record=records.append)
        adapter = Mock(side_effect=capture.from_capture)
        with self.assertRaisesRegex(ValueError, "upstream"):
            run_module(quant_module(adapter), "backtest", dict(row=capture.row, cutoff=capture.cutoff),
                       parent=parent, record=records.append)
        adapter.assert_not_called()
        self.assertEqual([r["status"] for r in records], ["verified", "rejected"])
        self.assertEqual(records[-1]["phase"], "input")

    def test_evidence_versions_and_check_names_must_agree_even_with_new_ids(self):
        from dataclasses import asdict

        host = inventory()
        sample, current = host.base, host.latest
        packet = quant_comparison_input([sample, current], **host.query)
        for source_changes, changes in (
            ({"version": "future"}, {}),
            ({"input_checks": ["other"]}, {}),
            ({}, {"version": "1"}),
            ({}, {"version": "scenario-score/1"}),
            ({}, {"input_checks": ["stored_bytes_against_registered_metadata"]}),
            ({}, {"version": "3"}),
            ({}, {"version": "3", "input_checks": ["unrelated"]}),
            ({}, {"version": "3", "input_checks": ["registered_fields_at_stored_record_index"]}),
        ):
            source = dict(sample.collection_receipt, **source_changes)
            receipt = dict(sample.evidence.receipt, parent_id=fingerprint(source), **changes)
            outcome = Outcome(receipt, sample.evidence.output, fingerprint(receipt))
            altered = replace(sample, evidence=outcome, collection_receipt=source)
            with self.subTest(source=source_changes, changes=changes):
                with self.assertRaises(ValueError):
                    host.compare(altered, current)
                self.assertEqual(host.records[-1]["status"], "rejected")
                inputs = dict(packet["inputs"], samples=[asdict(altered), asdict(current)])
                with self.assertRaisesRegex(ValueError, "checks|version"):
                    read_quant_input(dict(packet, inputs=inputs, input_id=fingerprint(inputs)))

    def test_checked_file_and_regular_row_are_compatible(self):
        import test_stored_capture
        from palamedes_sdk.quant_research import MetricSample

        stored = test_stored_capture.StoredCaptureTests()
        stored.setUp()
        outcome = stored.convert()
        host = inventory()
        point = host.make_point(metric="stock", **{key: outcome.output[key] for key in (
            "subject", "value", "unit", "known_at", "event_time", "collected_at", "evidence_id", "revision")})
        first = MetricSample(point, outcome, stored.receipts[0])
        latest = host.sample(2, 110, source_id="demo")
        packet = quant_comparison_input([first, latest], **dict(host.query, cutoff=test_stored_capture.COMMITTED))
        samples, query = read_quant_input(packet)
        self.assertEqual({item.evidence.receipt["version"] for item in samples}, {"2", "3"})
        self.assertEqual(host.compare(*samples, **query).output["difference"], "10")
        self.assertEqual(len(stored.reads), 1)

    def test_ledger_resolution_requires_the_right_collection_source(self):
        from types import SimpleNamespace

        host = inventory()
        point, result = host.base.point, host.base.evidence
        observed = SimpleNamespace(event_type="metric.observed", record_id=point["point_id"], payload=point,
                                   recorded_at=point["collected_at"], event_hash="head")
        registered = SimpleNamespace(event_type="evidence.registered", record_id=point["evidence_id"],
                                     payload=result.output, recorded_at=point["collected_at"])
        ledger = SimpleNamespace(events=lambda: [registered, observed],
                                 verify=lambda: dict(valid=True, events=2, fingerprint="head"))
        source = dict(host.base.collection_receipt, version="unsupported")
        receipt = dict(result.receipt, parent_id=fingerprint(source))
        changed = Outcome(receipt, result.output, fingerprint(receipt))
        with self.assertRaisesRegex(ValueError, "version"):
            metric_samples_from_ledger(ledger, lambda _: (changed, source), **host.query)
        registered.recorded_at = "2026-01-04T00:00:00Z"
        self.assertEqual(metric_samples_from_ledger(ledger, self.fail, **host.query), ())
