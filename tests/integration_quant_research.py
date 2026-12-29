"""Run with the same host packages as integration_capture.py."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from capture_evidence_verifier import verify_capture_artifact_link
from investment_intelligence.adapters.dataground import DataGroundEvidenceAdapter
from investment_intelligence.ledger import InvestmentLedger
from investment_intelligence.timeseries import MetricPoint, TimeSeriesStore

from palamedes_sdk.quant_research import comparison_observations, metric_samples_from_ledger
from test_quant_research import QuantComparisonCases, day


class HostSeriesTests(QuantComparisonCases, unittest.TestCase):
    verify_link = staticmethod(verify_capture_artifact_link)
    from_capture = staticmethod(DataGroundEvidenceAdapter.from_capture)

    @staticmethod
    def make_point(**kwargs):
        return MetricPoint(**kwargs).to_dict()

    def test_late_source_with_an_earlier_metric_timestamp_fails_before_resolution(self):
        with tempfile.TemporaryDirectory() as parent:
            ledger = InvestmentLedger(parent)
            for item in (self.base, self.sample(2, 110, collected=4)):
                point = dict(item.point, collected_at=item.point["event_time"])
                evidence = item.evidence.output
                with patch("investment_intelligence.ledger.utc_now", return_value=day(3)):
                    ledger.append_many([("evidence.registered", evidence["evidence_id"], evidence),
                                        ("metric.observed", point["point_id"], point)])
            head = ledger.fingerprint
            self.assertTrue(ledger.verify()["valid"])
            with self.assertRaisesRegex(ValueError, "times"):
                metric_samples_from_ledger(ledger, self.fail, **self.query)
            self.assertEqual(ledger.fingerprint, head)

    def test_late_ledger_events_do_not_trigger_resolution_before_registration(self):
        later = "2026-01-03T00:00:00.000000001Z"
        for event_type in ("metric.observed", "evidence.registered"):
            with self.subTest(event_type=event_type), tempfile.TemporaryDirectory() as parent:
                ledger = InvestmentLedger(parent)
                value = self.sample(1, 125, known=2, collected=2, revision="late")
                point, evidence = value.point, value.evidence.output
                entries = [("metric.observed", point["point_id"], point),
                           ("evidence.registered", evidence["evidence_id"], evidence)]
                for kind, key, payload in sorted(entries, key=lambda entry: entry[0] == event_type):
                    when = later if kind == event_type else day(3)
                    with patch("investment_intelligence.ledger.utc_now", return_value=when):
                        ledger.append(kind, key, payload)
                tip = ledger.fingerprint
                self.assertEqual(metric_samples_from_ledger(ledger, self.fail, **self.query), ())
                query = dict(self.query, cutoff=later)
                resolve = {evidence["evidence_id"]: (value.evidence, value.collection_receipt)}
                sample, = metric_samples_from_ledger(ledger, resolve.__getitem__, **query)
                self.assertEqual(sample.recorded_at, later)
                self.assertEqual(ledger.fingerprint, tip)

    def test_metric_and_evidence_registration_must_both_precede_the_cutoff(self):
        with tempfile.TemporaryDirectory() as parent:
            ledger = InvestmentLedger(parent)
            revised = self.sample(1, 99, known=2, collected=2, revision="registered later")
            sources = {}
            for sample in (self.base, self.latest, revised, self.sample(1, 1, metric="other")):
                evidence, point = sample.evidence.output, sample.point
                sources[evidence["evidence_id"]] = sample.evidence, sample.collection_receipt
                when = day(4) if sample is revised else day(2)
                with patch("investment_intelligence.ledger.utc_now", return_value=when):
                    ledger.append_many([("evidence.registered", evidence["evidence_id"], evidence),
                                        ("metric.observed", point["point_id"], point)])

            head = ledger.fingerprint
            rows = metric_samples_from_ledger(ledger, sources.__getitem__, **self.query)
            self.assertEqual(len(rows), 2)
            self.assertEqual(self.compare(*rows).output["baseline"]["value"], 105)
            later = dict(self.query, cutoff=day(4))
            rows = metric_samples_from_ledger(ledger, sources.__getitem__, **later)
            self.assertEqual(len(rows), 3)
            for query, selected in [(self.query, self.base), (later, revised)]:
                result = self.compare(*rows, **query)
                pair = comparison_observations(result, rows, **query)
                self.assertEqual(pair.checked_observations("quant"),
                                 [selected.evidence.checked_observation(), self.latest.evidence.checked_observation()])
            self.assertEqual(self.compare(*rows, **later).output["baseline"]["value"], 99)
            self.assertEqual(self.compare(*rows).output["baseline"]["value"], 105)
            self.assertEqual(ledger.fingerprint, head)
            with patch.object(ledger, "verify", return_value={"valid": True, "events": 8,
                                                               "fingerprint": "changed"}):
                with self.assertRaisesRegex(ValueError, "Ledger changed"):
                    metric_samples_from_ledger(ledger, sources.__getitem__, **later)
            sources[self.base.point["evidence_id"]] = self.latest.evidence, self.latest.collection_receipt
            with self.assertRaisesRegex(ValueError, "Registered evidence differs"):
                metric_samples_from_ledger(ledger, sources.__getitem__, **later)

    def test_publication_time_and_collection_time_answer_different_questions(self):
        samples = [self.base, self.latest, self.late]
        with tempfile.TemporaryDirectory() as parent:
            store = TimeSeriesStore(Path(parent) / "inventory.sqlite")
            store.append_many([MetricPoint(**sample.point) for sample in samples])
            rows = store.series("stock", "COPPER", as_known_at=day(3))
            self.assertEqual([row["value"] for row in rows], [125, 110])
            self.assertEqual(rows[0]["collected_at"], day(4))
            report = self.compare(*samples)
            self.assertEqual(report.output["baseline"]["value"], 105)
            self.assertEqual(report.output["difference"], "5")
            self.assertNotIn(rows[0]["evidence_id"], report.receipt["evidence_ids"])
            self.assertEqual(self.compare(*samples, cutoff=day(4)).output["difference"], "-15")


if __name__ == "__main__":
    unittest.main(verbosity=2)
