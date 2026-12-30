"""Compare independently supplied originals before any local planning assessment."""

from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from palamedes_observe import fingerprint
import palamedes_planning_brief as planning
from palamedes_sdk.modules import (
    Module, Observation, ObservationSet, SourcePolicy, run_module, verify_parent_observations,
)
from test_expert_prompt import RecordingProvider
from test_observation_set import cite_all, example_set, projected
from test_planning_checks import verdict
from test_planning_evidence import cite, local_observation


class DirectEvidenceTests(unittest.TestCase):
    def test_core_consumer_without_planning_can_check_ordered_observations(self):
        original = example_set()
        a, b = original.observations
        consumer = Module("audit", "1", (), lambda inputs, _: {"count": len(inputs["upstream"])},
                          lambda *_: ("checked",), consumes_observation_set=True)
        outcome = run_module(consumer, "", {}, record=lambda _: None, parent=original)
        saved = [*original.receipts(), outcome.receipt]
        independent = ObservationSet.from_dict(json.loads(json.dumps(original.to_dict())))
        self.assertIsNone(verify_parent_observations(
            saved, outcome.receipt_id, original.checked_observations(), expected_evidence=independent,
        ))
        for other in (a, ObservationSet((b, a)), ObservationSet((a, projected("x", "New claim.")))):
            with self.assertRaisesRegex(ValueError, "evidence differs"):
                verify_parent_observations(saved, outcome.receipt_id, original.checked_observations(),
                                           expected_evidence=other)

    def test_verified_ancestors_can_be_supplied_in_an_independent_order(self):
        group = ObservationSet((projected("a", "First."), projected("b", "Second.")))
        consumer = Module("audit", "1", (), lambda *_: {"checked": True},
                          lambda *_: ("checked",), consumes_observation_set=True)
        result = run_module(consumer, "", {}, record=lambda _: None, parent=group)
        # The topological order in a receipt log can differ from the consumer's input order.
        chain = [*reversed(group.receipts()), result.receipt]
        verify_parent_observations(chain, result.receipt_id, group.checked_observations(), expected_evidence=group)
        with self.assertRaisesRegex(ValueError, "evidence differs"):
            verify_parent_observations(chain, result.receipt_id, group.checked_observations(),
                                       expected_evidence=ObservationSet(tuple(reversed(group.observations))))


class ExpectedEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.mission = {"mission": "승인 조건을 정해"}
        self.provider = RecordingProvider([])
        self.assess = Mock(return_value=verdict(False))
        self.policy = SourcePolicy((("inventory", "1"),), required_domains=("inventory",))

    def _plan(self, evidence, **options):
        parents, records = [], []
        if isinstance(evidence, ObservationSet):
            cite_all(self.provider.payloads[-1], evidence.checked_observations())
            parents = evidence.receipts()
        elif evidence is not None:
            cite(self.provider.payloads[-1], evidence.checked_observation())
            parents = [*getattr(evidence, "parents", ()), evidence.receipt]
        settings = dict(evidence=evidence, planning_stage="direction", **options)
        self.preview = planning.preview_planning_prompt(self.mission, **settings)
        self.generation = planning.generate_planning_brief(
            self.mission, self.provider, record=records.append, expected_preview=self.preview,
            assess=self.assess, **settings,
        )
        receipt, = records
        self.chain = dict(receipt=receipt, receipt_id=fingerprint(receipt), parents=parents)
        self.assess.reset_mock()

    def _replay(self, **settings):
        return planning.verify_planning_generation(
            self.generation, **self.chain, mission_record=self.mission, **settings,
        )

    def test_replay_with_and_without_the_original_observation(self):
        evidence = local_observation()
        self._plan(evidence)
        base = self._replay(expected_preview=self.preview, include_review_summary=True)
        self.assertNotIn("evidence_checked", base)
        for saved in (evidence, Observation.from_dict(evidence.export_observation())):
            before = deepcopy(saved)
            report = self._replay(expected_preview=self.preview, expected_evidence=saved, include_review_summary=True)
            self.assertEqual(saved, before)
            self.assertEqual(report, dict(base, evidence_checked=True))
            self.assertNotIn("private-path", str(report))
            self.assertNotIn(evidence.output["note"], str(report))
        self.assertEqual(self.provider.calls, 2)
        self.assertFalse(base["execution_authority_issued"])

    def test_same_statement_from_another_run_does_not_match(self):
        pair = example_set()
        self._plan(pair)
        a, b = pair.observations
        replacement = projected(a.observation["evidence_id"], a.observation["statement"])
        self.assertEqual(a.observation, replacement.observation)
        self.assertNotEqual(a.receipt_id, replacement.receipt_id)
        with self.assertRaisesRegex(ValueError, "evidence differs"):
            self._replay(expected_evidence=ObservationSet((replacement, b)), assess=self.assess)
        self.assess.assert_not_called()

    def test_reordered_and_omitted_inputs_are_rejected_before_host_callbacks(self):
        pair = example_set()
        self._plan(pair, source_policy=self.policy)
        a, b = pair.observations
        args = dict(expected_preview=self.preview, source_policy=self.policy, assess=self.assess)
        for change in (a, b, ObservationSet((b, a)), ObservationSet((a, b, projected("c", "Extra.")))):
            with self.assertRaisesRegex(ValueError, "evidence differs"):
                self._replay(expected_evidence=change, **args)
        self.assess.assert_not_called()
        checked = self._replay(expected_evidence=ObservationSet.from_dict(pair.to_dict()), **args)
        self.assertTrue(checked["preview_checked"] and checked["source_policy_checked"] and checked["evidence_checked"])
        self.assertTrue(checked["assessment_rechecked"])
        self.assertFalse(checked["overall_valid"])
        self.assess.assert_called_once()

    def test_invalid_projection_changed_parent_and_private_output_are_rejected(self):
        evidence = local_observation()
        self._plan(evidence)
        changed = replace(evidence, output=dict(evidence.output, internal="different"))
        original = Observation.from_dict(evidence.export_observation())
        other = replace(original, observation=dict(original.observation, statement="Different."))
        private = local_observation(fields=None)
        for invalid in (changed, other, private, original.to_dict(), {}, [], (), False, "",
                        replace(original, parents=(private.receipt,)), replace(original, receipt_id="b"*64)):
            with self.subTest(kind=type(invalid).__name__), self.assertRaises(ValueError):
                self._replay(expected_evidence=invalid, assess=self.assess)
        self.assess.assert_not_called()

    def test_validated_original_still_requires_the_recorded_sources(self):
        pair = example_set()
        self._plan(pair)
        bad = deepcopy(self.chain)
        bad["parents"][0]["output_id"] = "b" * 64
        with self.assertRaises(ValueError):
            planning.verify_planning_generation(self.generation, expected_evidence=pair, **bad)
        # ObservationSet was valid at construction, its nested dicts are still mutable.
        pair.observations[-1].parents[0].update(output_id="b"*64)
        with self.assertRaises(ValueError):
            self._replay(expected_evidence=pair, assess=self.assess)
        self.assess.assert_not_called()

    def test_expected_evidence_does_not_replace_required_versions_or_preview(self):
        pair = example_set()
        self._plan(pair, source_policy=self.policy)
        with self.assertRaises(ValueError):
            self._replay(expected_evidence=pair, source_policy=SourcePolicy((("inventory", "2"),)))
        wrong = dict(self.preview, input_id="a" * 64)
        with self.assertRaises(ValueError):
            self._replay(expected_evidence=pair, expected_preview=wrong, source_policy=self.policy)
        # Supplying the evidence alone must not imply any of the other checks.
        result = planning.verify_planning_generation(self.generation, **self.chain, expected_evidence=pair)
        self.assertTrue(result["evidence_checked"])
        self.assertFalse(result["inputs_checked"] or result["mission_checked"])
        self.assertNotIn("preview_checked", result)
        self.assertNotIn("source_policy_checked", result)

    def test_no_sources_does_not_pass_an_independent_check(self):
        self._plan(None)
        self.assertNotIn("evidence_checked", self._replay())
        with self.assertRaisesRegex(ValueError, "evidence differs"):
            self._replay(expected_evidence=local_observation(), assess=self.assess)
        self.assess.assert_not_called()

    def test_cli_reads_each_independent_file_once(self):
        pair = example_set()
        self._plan(pair)
        expected = self._replay(expected_evidence=pair)
        with TemporaryDirectory() as root:
            files = {name: str(Path(root, name)) for name in ("chain", "plan", "mission", "first", "second")}
            data = [self.chain, self.generation, self.mission, *(s.to_dict() for s in pair.observations)]
            for path, item in zip(files.values(), data):
                Path(path).write_text(json.dumps(item), encoding="utf-8")
            args = SimpleNamespace(generation=files["plan"], receipt=files["chain"], mission=files["mission"],
                                   evidence=[files["first"], files["second"]])
            output = StringIO()
            with patch.object(planning, "_read_object", wraps=planning._read_object) as reads, redirect_stdout(output):
                planning.cmd_planning_verify(args)
            self.assertCountEqual([call.args[0] for call in reads.call_args_list], list(files.values()))
            self.assertEqual(json.loads(output.getvalue()), expected)
            args.evidence.reverse()
            output = StringIO()
            with self.assertRaisesRegex(ValueError, "evidence differs"), redirect_stdout(output):
                planning.cmd_planning_verify(args)
            self.assertEqual(output.getvalue(), "")
