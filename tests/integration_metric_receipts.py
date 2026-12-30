"""Persist capture receipts with temporary investment records and reopen the host ledger."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import integration_quant_research
import integration_stored_capture
from investment_intelligence.ledger import InvestmentLedger, LedgerConflictError

from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, preview_planning_prompt, verify_planning_generation
from palamedes_sdk.context_binding import context_binding
from palamedes_sdk.modules import SourcePolicy
from palamedes_sdk.quant_planning import comparison_context
from palamedes_sdk.quant_research import (
    MetricSample, comparison_observations, metric_ledger_records, metric_samples_from_ledger,
)
from test_expert_prompt import RecordingProvider
from test_observation_set import cite_all
from test_quant_research import day


class StoredReceiptHostTests(unittest.TestCase):
    def setUp(self):
        parent = tempfile.TemporaryDirectory()
        self.addCleanup(parent.cleanup)
        self.root = Path(parent.name)
        self.ledger = InvestmentLedger(self.root)
        self.series = integration_quant_research.HostSeriesTests()
        self.addCleanup(self.series.doCleanups)
        self.series.setUp()

    def register(self, *samples, when=day(3)):
        records = [row for sample in samples for row in metric_ledger_records(sample)]
        with patch("investment_intelligence.ledger.utc_now", return_value=when):
            self.ledger.append_many(records, expected_fingerprint=self.ledger.fingerprint)

    def test_reopen_prior_and_corrected_readings_without_a_resolver(self):
        self.register(self.series.base, self.series.latest)
        later = "2026-01-03T00:00:00.000000001Z"
        self.register(self.series.sample(1, 125, known=2, collected=2, revision="corrected"), when=later)
        report = self.ledger.verify()
        self.assertEqual(report["events"], 9)
        for cutoff, expected in ((day(3), "5"), (later, "-15")):
            query = dict(self.series.query, cutoff=cutoff)
            samples = metric_samples_from_ledger(InvestmentLedger(self.root), use_recorded_receipts=True, **query)
            result = self.series.compare(*samples, **query)
            self.assertEqual(result.output["difference"], expected)
        self.assertEqual(report, self.ledger.verify())

    def test_stale_writes_and_duplicate_retries_leave_no_partial_entries(self):
        head = self.ledger.fingerprint
        self.register(self.series.base)
        state = self.ledger.verify()
        with self.assertRaises(LedgerConflictError):
            self.ledger.append_many(metric_ledger_records(self.series.latest), expected_fingerprint=head)
        with self.assertRaises(LedgerConflictError):
            self.register(self.series.latest, self.series.base)
        self.assertEqual(state, self.ledger.verify())
        self.register(self.series.latest)
        self.assertEqual(self.ledger.verify()["events"], 6)
        records = self.ledger.records("palamedes.metric.receipt")
        self.assertEqual(len(records), 2)
        for private in ("private-path", "transformation_lineage", "Inventory was"):
            self.assertNotIn(private, json.dumps(records))

    def test_a_link_is_required_for_each_eligible_metric_on_the_host(self):
        self.register(self.series.base)
        first, _, last = metric_ledger_records(self.series.latest)
        with patch("investment_intelligence.ledger.utc_now", return_value=day(3)):
            self.ledger.append_many([first, last])
        self.assertTrue(self.ledger.verify()["valid"])
        with self.assertRaisesRegex(ValueError, "Missing metric receipt"):
            metric_samples_from_ledger(self.ledger, use_recorded_receipts=True, **self.series.query)

    def test_checked_artifact_and_row_reach_planning_after_reopening(self):
        source = integration_stored_capture.StoredArtifactHostTests()
        self.addCleanup(source.doCleanups)
        source.setUp()
        if not sys.platform.startswith("linux"):
            source.store("report.txt", "text/plain", b"inventory report: 100 tonnes")
            source.fields = None
        outcome = source.convert()
        point = self.series.make_point(metric="stock", **{k: outcome.output[k] for k in (
            "subject", "value", "unit", "event_time", "known_at", "collected_at", "revision", "evidence_id",
        )})
        stored = MetricSample(point, outcome, source.records[0])
        self.register(stored, self.series.latest)
        query = self.series.query
        ledger = InvestmentLedger(self.root)
        before = ledger.fingerprint
        samples = metric_samples_from_ledger(ledger, use_recorded_receipts=True, **query)
        self.assertEqual(samples[0].evidence.receipt["input_checks"], outcome.receipt["input_checks"])
        result = self.series.compare(*samples)
        self.assertEqual(result.output["difference"], "10")
        sources = comparison_observations(result, samples, **query)
        context = comparison_context(result, samples, evidence=sources, **query)
        binding = context_binding("quant", context, sources)
        policy = SourcePolicy((("quant", "2"), ("quant", "3")), required_domains=("quant",))
        mission = {"mission": "승인 조건"}
        options = dict(planning_stage="direction", evidence=sources, source_policy=policy, context=context,
                       expected_context_binding=binding, expert_depth=2, expert_full=True)
        preview = preview_planning_prompt(mission, **options)
        provider = RecordingProvider([{"text": "criteria"}, {"Decision Gate": "test constraints"},
                                      {"text": "Apply Decision Gate"}, {"pass": True, "issues": []},
                                      {"text": "Check Decision Gate"}, {"pass": True, "issues": []}])
        cite_all(provider.payloads[-1], sources.checked_observations())
        receipts = []
        plan = generate_planning_brief(mission, provider, record=receipts.append, **options)
        receipt, = receipts
        self.assertEqual(receipt["input_id"], preview["input_id"])
        audit = verify_planning_generation(
            plan, receipt, fingerprint(receipt), parents=sources.receipts(), mission_record=mission, context=context,
            expected_context_binding=binding, source_policy=policy, expected_evidence=sources,
        )
        self.assertTrue(audit["evidence_checked"])
        self.assertTrue(audit["inputs_checked"] and audit["context_binding_checked"] and audit["full_reviewed"])
        self.assertFalse(audit["execution_authority_issued"])
        self.assertEqual(audit["selected_stage"], "D7")
        wire = json.dumps([plan, provider.inputs, ledger.records("palamedes.metric.receipt")])
        for private in ("storage_uri", source.path.name, "private-marker", "private-path", "value_preview"):
            self.assertNotIn(private, wire)
        self.assertEqual(ledger.fingerprint, before)


if __name__ == "__main__":
    unittest.main()
