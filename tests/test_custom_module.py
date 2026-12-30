"""Local modules use the same names for selection, execution and evidence policy."""

from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, preview_planning_prompt, verify_planning_generation
from palamedes_sdk.expert_catalog import export_catalog, read_catalogs
from palamedes_sdk.expert_domains import domain_techniques, planning_techniques
from palamedes_sdk.expert_prompt import PromptProfile, Technique
from palamedes_sdk.expert_review import prepare_module_prompt, preview_module_prompt
from palamedes_sdk.modules import InputChecks, Module, Observation, SourcePolicy, run_module
from test_expert_prompt import RecordingProvider
from test_expert_review import StageProvider
from test_planning_evidence import cite
from test_quant_handoff import cli


class ModuleIdentityTests(unittest.TestCase):
    def test_reject_ambiguous_names_before_host_work(self):
        host = Mock(side_effect=AssertionError("Unexpected host call"))
        module = Module("audit", "1", (), host, host)
        for value in (" audit", "audit ", "1\t", "\u3000감사", "\n", "", None, 3, False, []):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    PromptProfile(value, ())
                with self.assertRaises(ValueError):
                    replace(module, domain=value)
                with self.assertRaises(ValueError):
                    replace(module, version=value)
                if value is not None:
                    with self.assertRaises(ValueError):
                        replace(module, upstream_domain=value)
                for pair in ((value, "1"), ("audit", value)):
                    with self.assertRaises(ValueError):
                        SourcePolicy((pair,))
        host.assert_not_called()

    def test_empty_catalog_preview_validates_domain(self):
        with tempfile.TemporaryDirectory() as root:
            request = Path(root) / "request"
            request.write_text("Check inventory", encoding="utf-8")
            args = ("prompt-preview", "--request-file", request, "--expert-depth", "0",
                    "--expert-catalog", "unused.tsv", "--module", "audit ")
            self.assertIn("domain", cli(root, *args, success=False))

    def test_preserve_exact_legacy_receipts(self):
        module = Module("audit", "1", (), lambda *_: {"id": "r1", "note": " unchanged "},
                        lambda *_: ("r1",), observation_fields=("id", "note"))
        saved = run_module(module, "", {}, record=[].append).export_observation()
        # Earlier hosts could produce a receipt whose identifiers contained outer whitespace.
        saved["receipt"].update(domain="audit ", version=" 1")
        saved["receipt_id"] = fingerprint(saved["receipt"])
        original = Observation.from_dict(saved)
        self.assertEqual(original.to_dict(), saved)
        with self.assertRaises(ValueError):
            SourcePolicy((("audit", "1"),)).require((original.receipt,))

    def test_internal_spaces_and_case_are_significant(self):
        module = Module("자료 감사", "제 1판 RC", (), lambda *_: {"ok": True}, lambda *_: ("r1",))
        item = run_module(module, "", {}, record=[].append)
        SourcePolicy((("자료 감사", "제 1판 RC"),)).require((item.receipt,))
        for pair in (("자료감사", module.version), (module.domain, "제 1판 rc")):
            with self.assertRaises(ValueError):
                SourcePolicy((pair,)).require((item.receipt,))


# A fourth domain with a host-owned technique, validation and disclosure rules.
METHOD = Technique("audit", "Set Difference", "누락 대조|missing records", "Compare expected and received IDs",
                   "Count each missing ID once", "Sample inventory procedure")
REQUEST = "누락 대조"
BATCH = {"expected": ["local-a", "local-b"], "received": ["local-b"]}


def audit_module(catalog):
    def check_ids(batch):
        for key in ("expected", "received"):
            ids = batch[key]
            if (not isinstance(ids, list) or not all(isinstance(i, str) and i.strip() for i in ids)
                    or len(set(ids)) != len(ids)):
                raise ValueError("Expected distinct record IDs")
        return InputChecks(("unique_ids",))

    def compare_ids(batch, guidance):
        missing = sorted(set(batch["expected"]) - set(batch["received"]))
        return {"id": "sample-run", "note": f"Missing records: {len(missing)}", "private_ids": missing}

    def verify_count(batch, result):
        missing = sorted(i for i in batch["expected"] if i not in batch["received"])
        if result["private_ids"] != missing or result["note"] != f"Missing records: {len(missing)}":
            raise ValueError("Incorrect inventory report")
        return ("sample-run",)

    return Module("audit", "1", domain_techniques("audit", catalog=catalog), compare_ids, verify_count,
                  check_input=check_ids, observation_fields=("id", "note"))


class CustomModuleTests(unittest.TestCase):
    def test_custom_catalog_to_checked_planning_citation(self):
        with tempfile.TemporaryDirectory() as root:
            table = Path(root) / "audit.tsv"
            export_catalog(table, domains=("audit",), catalog=(METHOD,))
            module = audit_module(read_catalogs(table))
            request = Path(root) / "request"
            request.write_text(REQUEST, encoding="utf-8")
            preview = cli(root, "prompt-preview", "--module", "audit", "--module-version", "1",
                          "--request-file", request, "--expert-catalog", table, "--expert-depth", "2")
        self.assertEqual(preview, preview_module_prompt(module, REQUEST, depth=2, module_version="1"))
        checkpoints = []
        packet = prepare_module_prompt(module, REQUEST, StageProvider(), depth=2, checkpoint=checkpoints.append,
                                       expected_preview=preview)
        replay = StageProvider()
        self.assertEqual(prepare_module_prompt(module, REQUEST, replay, depth=2, resume=checkpoints[-1],
                                               expected_preview=preview), packet)
        self.assertFalse(replay.calls)
        outcome = run_module(module, REQUEST, BATCH, record=[].append, prepared_prompt=packet, expected_preview=preview)
        self.assertEqual(outcome.receipt["terms"], [METHOD.term])
        self.assertEqual(outcome.output["private_ids"], ["local-a"])
        evidence = Observation.from_dict(json.loads(json.dumps(outcome.export_observation())))
        self.assertEqual(evidence.checked_observation(), {"evidence_id": "sample-run", "statement": "Missing records: 1"})

        mission = {"mission": REQUEST}
        policy = SourcePolicy((("audit", "1"),), required_checks=(("audit", "unique_ids"),))
        options = dict(planning_stage="direction", source_policy=policy, evidence=evidence,
                       supporting_domains=("audit",), techniques=planning_techniques(("audit",), module.techniques))
        expected = preview_planning_prompt(mission, **options)
        self.assertEqual([t["term"] for t in expected["guidance"]["techniques"]], [METHOD.term])
        provider = RecordingProvider([])
        cite(provider.payloads[-1], evidence.checked_observation())
        receipts = []
        result = generate_planning_brief(mission, provider, expected_preview=expected, record=receipts.append, **options)
        receipt, = receipts
        report = verify_planning_generation(
            result, receipt, fingerprint(receipt), parents=[evidence.receipt], mission_record=mission,
            source_policy=policy, expected_preview=expected, expected_evidence=evidence, include_evidence_summary=True,
        )
        self.assertTrue(report["preview_checked"])
        self.assertEqual(report["evidence_summary"]["direct_sources"], [
            dict(domain="audit", version="1", input_checks=["unique_ids"], required_checks=["unique_ids"]),
        ])
        for private in ("local-a", "local-b", "private_ids"):
            self.assertNotIn(private, str([evidence.to_dict(), expected, provider.inputs, result, report]))

    def test_duplicates_are_rejected_without_a_citation(self):
        receipts = []
        with self.assertRaisesRegex(ValueError, "distinct"):
            run_module(audit_module((METHOD,)), REQUEST, dict(BATCH, received=["a", "a"]), record=receipts.append)
        self.assertEqual(receipts[0]["status"], "rejected")
        self.assertNotIn("observation_id", receipts[0])

    def test_reject_unregistered_version_or_check(self):
        source = run_module(audit_module((METHOD,)), REQUEST, BATCH, record=[].append)
        provider = RecordingProvider([])
        for policy in (SourcePolicy((("audit", "2"),)),
                       SourcePolicy((("audit", "1"),), required_checks=(("audit", "other"),))):
            with self.assertRaises(ValueError):
                generate_planning_brief({"mission": REQUEST}, provider, evidence=source, source_policy=policy,
                                        record=[].append)
        self.assertEqual(provider.calls, 0)
