"""Replay the host's decision and the inputs used by the planning module."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock

from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, verify_planning_generation
from test_expert_prompt import RecordingProvider
from test_planning_evidence import cite, local_observation


CLI = Path(__file__).resolve().parents[1] / "palamedes.py"


def verdict(accepted):
    return {
        "actionable": accepted,
        "decision": "accept" if accepted else "reject",
        "reason_codes": [] if accepted else ["requires_operator"],
    }


class PlanningCheckTests(unittest.TestCase):
    def setUp(self):
        self.mission = {"mission": "승인 조건을 정해"}
        self.context = "Private host context\n"
        self.records, self.parents = [], []

    def plan(self, *, steps=(), evidence=None, **overrides):
        provider = RecordingProvider(steps)
        if evidence is not None:
            self.parents = [evidence.receipt]
            cite(provider.payloads[-1], evidence.checked_observation())
        settings = dict(record=self.records.append, planning_stage="direction", context=self.context,
                        evidence=evidence, max_calls=8)
        return generate_planning_brief(self.mission, provider, **{**settings, **overrides})

    def replay(self, result, **kwargs):
        # Recompute the outer digest so these tests exercise the inner checks as well.
        receipt = dict(self.records[-1], output_id=fingerprint(result))
        return verify_planning_generation(result, receipt, fingerprint(receipt), parents=self.parents, **kwargs)

    def test_full_replay_preserves_sources_without_recording_private_context(self):
        steps = [{"text": "criteria"}, {"Decision Gate": "exit before commitment"},
                 {"text": "Apply the Decision Gate."}, {"pass": True, "issues": []}]
        result = self.plan(steps=steps, expert_depth=2, evidence=local_observation(), plan_scale="decision")
        self.assertNotIn("Private host context", str(result) + str(self.records))
        self.assertEqual(result["planning_inputs"]["input_id"], self.records[-1]["input_id"])
        for mission in (None, self.mission):
            for context in (None, self.context):
                with self.subTest(mission=bool(mission), context=bool(context)):
                    report = self.replay(result, mission_record=mission, context=context)
                    self.assertEqual(report["mission_checked"], bool(mission))
                    self.assertEqual(report["context_checked"], bool(context))
                    self.assertEqual(report["inputs_checked"], bool(mission and context))
                    self.assertFalse(report["execution_authority_issued"])
        for other in ("", self.context.strip(), "another context"):
            with self.assertRaisesRegex(ValueError, "context"):
                self.replay(result, mission_record=self.mission, context=other)

    def test_modified_input_digest_and_settings_do_not_replay(self):
        result = self.plan(context="", plan_scale="service")
        self.assertTrue(self.replay(result, mission_record=self.mission)["inputs_checked"])
        for key, value in [("input_id", "0" * 64), ("expert_depth", 2), ("expert_depth", False),
                           ("max_calls", 12), ("max_calls", True), ("max_calls", 1),
                           ("planning_stage", "approval"), ("plan_scale", "auto"),
                           ("plan_scale", "decision"), ("contract", "unrecognized")]:
            with self.subTest(key=key, value=value):
                modified = deepcopy(result)
                modified["planning_inputs"][key] = value
                with self.assertRaises(ValueError):
                    self.replay(modified, mission_record=self.mission)
        self.records[-1]["input_id"] = "0" * 64
        with self.assertRaises(ValueError):
            self.replay(result, mission_record=self.mission)
        result["planning_inputs"]["input_id"] = self.records[-1]["input_id"]
        with self.assertRaisesRegex(ValueError, "input fingerprint"):
            self.replay(result, mission_record=self.mission)

    def test_legacy_replay_does_not_infer_input_or_host_validation(self):
        result = self.plan()
        for key in ("planning_inputs", "reality_validation", "overall_valid"):
            result.pop(key, None)
        report = self.replay(result, mission_record=self.mission)
        self.assertTrue(report["valid"])
        self.assertFalse(report["inputs_checked"])
        self.assertFalse(report["context_checked"])
        self.assertFalse(report["assessment_rechecked"])
        self.assertNotIn("actionable", report)
        self.assertNotIn("decision", report)
        with self.assertRaisesRegex(ValueError, "Legacy"):
            self.replay(result, mission_record=self.mission, context=self.context)

    def test_actionability_is_distinct_from_structure_and_requires_a_trusted_assessor(self):
        for accepted in (False, True):
            with self.subTest(accepted=accepted):
                def assess(brief, context):
                    self.assertEqual(context, self.context)
                    brief.clear()
                    return verdict(accepted)

                result = self.plan(assess=assess)
                self.assertTrue(result["planning_brief"]["outcome"])
                report = self.replay(result, mission_record=self.mission, context=self.context)
                self.assertTrue(report["valid"])
                self.assertFalse(report["assessment_rechecked"])
                self.assertIs(report["overall_valid"], accepted)
                self.assertFalse(report["execution_authority_issued"])
                for key, value in verdict(accepted).items():
                    self.assertEqual(report[key], value)
                replayed = self.replay(result, mission_record=self.mission, context=self.context, assess=assess)
                self.assertEqual(replayed, dict(report, assessment_rechecked=True))
                with self.assertRaisesRegex(ValueError, "assessment mismatch"):
                    self.replay(result, mission_record=self.mission, context=self.context,
                                assess=lambda *_: verdict(not accepted))
                check = Mock()
                with self.assertRaisesRegex(ValueError, "original planning inputs"):
                    self.replay(result, mission_record=self.mission, assess=check)
                check.assert_not_called()

    def test_inconsistent_or_missing_decisions_are_rejected(self):
        result = self.plan(assess=lambda *_: verdict(False))
        with self.assertRaisesRegex(TypeError, "assessment callback"):
            self.replay(result, context=self.context, mission_record=self.mission, assess=True)
        for change in ({"overall_valid": True}, {"overall_valid": 0}, {"reality_validation": verdict(True)},
                       {"reality_validation": None}):
            with self.assertRaises(ValueError):
                self.replay(dict(result, **change))
        stripped = deepcopy(result)
        del stripped["overall_valid"], stripped["reality_validation"]
        with self.assertRaises(ValueError):
            self.replay(stripped)
        for key, value in [("actionable", 0), ("decision", "accept"), ("reason_codes", []),
                           ("reason_codes", [" "]), ("reason_codes", [1]), ("structurally_valid", False),
                           ("execution_authority_issued", True)]:
            with self.subTest(key=key):
                malformed = {**verdict(False), key: value}
                with self.assertRaises(ValueError):
                    self.plan(assess=lambda *_: malformed)
                self.assertEqual(self.records[-1]["status"], "rejected")

    def test_bad_context_or_callback_stops_before_provider(self):
        for change in ({"context": None}, {"assess": True}):
            provider = Mock()
            with self.assertRaises((TypeError, ValueError)):
                generate_planning_brief(self.mission, provider, **change)
            provider.stream.assert_not_called()

    def test_cli_keeps_a_rejection_visible_and_checks_a_supplied_context_file(self):
        result = self.plan(assess=lambda *_: verdict(False))
        receipt = self.records[-1]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            argv = [sys.executable, "-B", str(CLI), "planning-verify"]
            for name, data in [("mission", self.mission), ("generation", result),
                               ("receipt", {"receipt": receipt, "receipt_id": fingerprint(receipt)})]:
                file = root / (name + ".json")
                file.write_text(json.dumps(data), encoding="utf-8")
                argv.extend(["--" + name, str(file)])
            context = root / "context.txt"
            context.write_text(self.context, encoding="utf-8")
            argv.extend(["--context-file", str(context)])
            proc = subprocess.run(argv, cwd=root, capture_output=True, text=True, timeout=15, check=True)
            self.assertNotIn("Private host context", proc.stdout)
            report = json.loads(proc.stdout)
            self.assertTrue(report["inputs_checked"])
            self.assertTrue(report["valid"])
            self.assertTrue(report["structurally_valid"])
            self.assertFalse(report["overall_valid"])
            self.assertEqual(report["decision"], "reject")
            self.assertEqual(report["reason_codes"], ["requires_operator"])
            for value in ("different", None):
                if value is None:
                    context.unlink()
                else:
                    context.write_text(value, encoding="utf-8")
                proc = subprocess.run(argv, cwd=root, capture_output=True, text=True, timeout=15)
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn("context", proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)
