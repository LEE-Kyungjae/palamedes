"""Expose only the check labels on verified direct inputs, in the consumer's citation order."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from palamedes_observe import fingerprint
from palamedes_planning_brief import (
    generate_planning_brief, preview_planning_prompt, verify_planning_generation, write_generation,
)
from palamedes_sdk.modules import (
    Module, Observation, ObservationSet, SourcePolicy, run_module, verify_parent_observations,
)
from test_evidence_checks import ALLOWED, FILE, MISSION, ROW, stored_observation, verified_point
from test_expert_prompt import RecordingProvider
from test_observation_set import cite_all
from test_quant_handoff import cli


def saved_generation(source=None, **options):
    provider = RecordingProvider([])
    parents, records = [], []
    if source is not None:
        if isinstance(source, ObservationSet):
            items = source.checked_observations()
            parents = source.receipts()
        else:
            items = [source.checked_observation()]
            parents = [*source.parents, source.receipt]
        cite_all(provider.payloads[-1], items)
    generation = generate_planning_brief(
        MISSION, provider, planning_stage="direction", evidence=source, record=records.append, **options,
    )
    receipt, = records
    return dict(generation=generation, receipt=receipt, receipt_id=fingerprint(receipt),
                mission_record=MISSION, parents=parents)


def report_for(saved, **kwargs):
    return verify_planning_generation(**saved, include_evidence_summary=True, **kwargs)["evidence_summary"]


def group_observation(name, checks, parent=None):
    point = verified_point(name, checks, parent=parent)
    return Observation.from_dict(point.export_observation(parents=[parent.receipt] if parent else []))


class EvidenceSummaryTests(unittest.TestCase):
    def test_no_evidence_is_distinct_from_omitted_comparison(self):
        saved = saved_generation()
        self.assertNotIn("evidence_summary", verify_planning_generation(**saved))
        self.assertEqual(report_for(saved), {
            "contract": "palamedes-evidence-summary/1", "direct_sources": [], "ancestor_count": 0,
            "supplied_evidence_checked": False, "source_policy_checked": False,
            "producer_checks_repeated": False, "execution_authority_issued": False,
        })
        unchecked = report_for(saved_generation(group_observation("source", ())))
        self.assertEqual(unchecked["direct_sources"], [
            dict(domain="quant", version="3", input_checks=[], required_checks=[]),
        ])
        self.assertFalse(unchecked["supplied_evidence_checked"])

    def test_qualification_records_do_not_imply_required_checks(self):
        for row in (True, False):
            item = stored_observation(row=row)
            saved = saved_generation(item)
            expected = [FILE, ROW] if row else [FILE]
            result = report_for(saved, source_policy=SourcePolicy(ALLOWED), expected_evidence=item)
            self.assertTrue(result["source_policy_checked"])
            self.assertTrue(result["supplied_evidence_checked"])
            self.assertFalse(result["producer_checks_repeated"])
            self.assertEqual(result["ancestor_count"], 1)
            self.assertEqual(result["direct_sources"], [
                dict(domain="quant", version="3", input_checks=expected, required_checks=[]),
            ])
            for key in ("evidence_id", "statement", "receipt_id", "parent_id", "guidance_id", "terms"):
                self.assertNotIn(key, json.dumps(result))

    def test_order_is_citation_order_and_shared_ancestors_count_once(self):
        parent = verified_point("internal-name", ("parent_only",), domain="collection")
        first = group_observation("private-first", (ROW,), parent)
        second = group_observation("private-second", (FILE,), parent)
        batch = ObservationSet((first, second))
        audit = Module("audit", "1", (), lambda *_: {"checked": True}, lambda *_: ("ok",),
                       consumes_observation_set=True)
        consumer = run_module(audit, "", {}, parent=batch, record=lambda _: None)
        chain = [parent.receipt, second.receipt, first.receipt, consumer.receipt]
        args = chain, consumer.receipt_id, batch.checked_observations()
        self.assertIsNone(verify_parent_observations(*args))
        result = verify_parent_observations(*args, expected_evidence=batch, include_evidence_summary=True)
        self.assertEqual(result["ancestor_count"], 1)
        self.assertEqual([r["input_checks"] for r in result["direct_sources"]], [[ROW], [FILE]])
        for value in ("private-", "internal-name", "parent_only", parent.receipt_id, first.receipt_id):
            self.assertNotIn(value, str(result))
        self.assertEqual(result, report_for(saved_generation(batch), expected_evidence=batch))

    def test_source_that_is_also_an_ancestor_is_not_counted_twice(self):
        parent = verified_point("storage", ("file_count",), domain="collection")
        child = group_observation("point", (ROW,), parent)
        evidence = ObservationSet((child, Observation.from_dict(parent.export_observation())))
        result = report_for(saved_generation(evidence))
        self.assertEqual(result["ancestor_count"], 0)
        self.assertEqual([r["domain"] for r in result["direct_sources"]], ["quant", "collection"])

    def test_repeated_domains_must_be_checked_individually(self):
        parent = verified_point("parent", (ROW,), domain="collection")
        batch = ObservationSet((group_observation("a", (FILE,), parent), group_observation("b", (ROW, FILE))))
        saved = saved_generation(batch)
        policy = SourcePolicy(ALLOWED, required_checks=(("quant", FILE),))
        rows = report_for(saved, source_policy=policy)["direct_sources"]
        self.assertEqual([r["required_checks"] for r in rows], [[FILE], [FILE]])
        self.assertEqual([r["input_checks"] for r in rows], [[FILE], [ROW, FILE]])
        with self.assertRaisesRegex(ValueError, ROW):
            report_for(saved, source_policy=SourcePolicy(ALLOWED, required_checks=(("quant", ROW),)))

    def test_summary_is_a_detached_copy(self):
        saved = saved_generation(stored_observation(row=True))
        checks = (("quant", FILE), ("quant", ROW))
        policy = SourcePolicy(ALLOWED, required_checks=checks)
        answer = report_for(saved, source_policy=policy)
        direct, = answer["direct_sources"]
        self.assertEqual(direct["required_checks"], sorted([FILE, ROW]))
        self.assertEqual(answer, report_for(saved, source_policy=SourcePolicy(ALLOWED, required_checks=checks[::-1])))
        direct["input_checks"].clear()
        direct["required_checks"].append("private")
        actual, = report_for(saved, source_policy=policy)["direct_sources"]
        self.assertEqual(actual["input_checks"], [FILE, ROW])
        self.assertEqual(actual["required_checks"], sorted([FILE, ROW]))

    def test_review_and_evidence_summaries_are_independent(self):
        saved = saved_generation(stored_observation(row=True))
        base = verify_planning_generation(**saved)
        both = verify_planning_generation(**saved, include_evidence_summary=True, include_review_summary=True)
        self.assertEqual(both.pop("evidence_summary"), report_for(saved))
        self.assertEqual(both, verify_planning_generation(**saved, include_review_summary=True))
        both.pop("review_summary")
        self.assertEqual(both, base)

    def test_failed_comparison_stops_before_assessment(self):
        saved = saved_generation(stored_observation(row=True))
        assess = Mock()
        with self.assertRaisesRegex(ValueError, "evidence differs"):
            report_for(saved, expected_evidence=stored_observation(row=False), assess=assess)
        for option in (1, 0, None, {}, "true"):
            with self.subTest(option=option), self.assertRaisesRegex(ValueError, "summary"):
                verify_planning_generation(**saved, include_evidence_summary=option, assess=assess)
        saved["parents"][-1]["input_checks"].clear()
        with self.assertRaises(ValueError):
            report_for(saved, assess=assess)
        assess.assert_not_called()

    def test_cli_rechecks_bound_files_and_fails_closed(self):
        evidence = stored_observation(row=True)
        policy = SourcePolicy((("quant", "3"),), required_checks=(("quant", ROW),))
        preview = preview_planning_prompt(MISSION, planning_stage="direction", evidence=evidence, source_policy=policy)
        saved = saved_generation(evidence, source_policy=policy, expected_preview=preview)
        with TemporaryDirectory() as folder:
            root = Path(folder)
            write_generation(root / "generation", saved["generation"])
            write_generation(root / "receipt", {k: saved[k] for k in ("parents", "receipt", "receipt_id")})
            write_generation(root / "mission", MISSION)
            write_generation(root / "preview", preview)
            write_generation(root / "source", evidence.to_dict())
            before = {path: path.read_bytes() for path in root.iterdir()}
            args = ["planning-verify", "--generation", "generation", "--receipt", "receipt", "--mission", "mission",
                    "--evidence-from", "quant", "3", "--evidence", "source", "--expect-preview", "preview"]
            strict = [*args, "--require-evidence-check", "quant", ROW]
            default = cli(folder, *strict)
            detailed = cli(folder, *strict, "--evidence-summary")
            summary = detailed.pop("evidence_summary")
            self.assertEqual(default, detailed)
            self.assertTrue(default["preview_checked"])
            self.assertEqual(summary, report_for(saved, expected_preview=preview, expected_evidence=evidence,
                                                 source_policy=policy))
            self.assertEqual(summary["direct_sources"][0]["required_checks"], [ROW])
            self.assertNotIn("재고 100톤", str(summary))
            self.assertNotIn("demo-1", str(summary))
            cli(folder, *args, "--evidence-summary", success=False)
            cli(folder, *strict, "--evidence-summary", "--require-evidence-check", "quant", "unknown", success=False)
            self.assertEqual(before, {path: path.read_bytes() for path in root.iterdir()})
