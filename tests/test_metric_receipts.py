"""Receipt-backed metric replay without an external outcome table."""

import json
import unittest
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import test_quant_research
from palamedes_observe import fingerprint
from palamedes_sdk.modules import Outcome
from palamedes_sdk.quant_research import (
    comparison_observations, metric_ledger_records, metric_samples_from_ledger, quant_comparison_input,
)
from test_quant_research import day


def ledger_with(*samples):
    events = []
    for sample in samples:
        for event, key, data in metric_ledger_records(sample):
            events.append(SimpleNamespace(event_type=event, record_id=key, payload=json.loads(json.dumps(data)),
                                          recorded_at=day(3), event_hash="head"))
    return SimpleNamespace(events=Mock(return_value=events),
                           verify=Mock(return_value=dict(valid=True, events=len(events), fingerprint="head")))


class MetricReceiptTests(unittest.TestCase):
    def setUp(self):
        self.host = test_quant_research.QuantResearchTests()
        self.host.setUp()
        self.base, self.latest = self.host.base, self.host.latest
        self.query = self.host.query

    def test_batch_keeps_only_the_original_receipts_and_point_fingerprint_in_the_link(self):
        original = deepcopy(self.base)
        evidence, link, point = metric_ledger_records(self.base)
        self.assertEqual(evidence, ("evidence.registered", self.base.point["evidence_id"], self.base.evidence.output))
        self.assertEqual(point, ("metric.observed", self.base.point["point_id"], self.base.point))
        self.assertEqual(link, ("palamedes.metric.receipt", point[1], {
            "contract": "palamedes-quant-metric-receipt/1",
            "point_fingerprint": fingerprint(point[2]),
            "collection_receipt": self.base.collection_receipt,
            "receipt": self.base.evidence.receipt, "receipt_id": self.base.evidence.receipt_id,
        }))
        for private in ("storage_uri", "private-path", self.base.evidence.output["claim"], "transformation_lineage"):
            self.assertNotIn(private, json.dumps(link))
        link[2]["receipt"].clear()
        link[2]["collection_receipt"].clear()
        point[2].clear()
        evidence[2].clear()
        self.assertEqual(self.base, original)

    def test_both_resolvers_reproduce_the_same_scoped_input_from_one_snapshot(self):
        entries = (self.base, self.latest, self.host.late, self.host.sample(5, 900))
        ledger = ledger_with(*entries)
        first = metric_samples_from_ledger(ledger, use_recorded_receipts=True, **self.query)
        ledger.events.assert_called_once_with()
        ledger.verify.assert_called_once_with()
        table = {s.point["evidence_id"]: (s.evidence, s.collection_receipt) for s in entries}
        legacy = metric_samples_from_ledger(ledger, table.__getitem__, **self.query)
        self.assertEqual(first, legacy)
        self.assertEqual(quant_comparison_input(first, **self.query), quant_comparison_input(legacy, **self.query))
        self.assertEqual(self.host.compare(*first).output["difference"], "5")
        next_query = dict(self.query, cutoff=day(4))
        revised = metric_samples_from_ledger(ledger, use_recorded_receipts=True, **next_query)
        self.assertEqual(self.host.compare(*revised, **next_query).output["difference"], "-15")
        self.assertEqual([s.recorded_at for s in revised], [day(3)] * 3)
        ledger.events()[0].payload.clear()
        ledger.events()[1].payload["collection_receipt"].clear()
        ledger.events()[2].payload.clear()
        self.assertEqual(first, legacy)

    def test_no_silent_fallback_when_the_selected_source_of_receipts_is_missing(self):
        table = {s.point["evidence_id"]: (s.evidence, s.collection_receipt) for s in (self.base, self.latest)}
        old = self.host._ledger_rows(self.base, self.latest)
        with self.assertRaisesRegex(ValueError, "Missing metric receipt"):
            metric_samples_from_ledger(old, use_recorded_receipts=True, **self.query)
        self.assertEqual(len(metric_samples_from_ledger(old, table.__getitem__, **self.query)), 2)
        current = ledger_with(self.base, self.latest)
        with self.assertRaises(KeyError):
            metric_samples_from_ledger(current, {}.__getitem__, **self.query)
        current.events()[4].payload.clear()
        self.assertEqual(len(metric_samples_from_ledger(current, table.__getitem__, **self.query)), 2)
        with self.assertRaises(ValueError):
            metric_samples_from_ledger(current, use_recorded_receipts=True, **self.query)

    def test_visible_revision_cannot_disappear_behind_a_missing_or_late_receipt(self):
        corrected = self.host.sample(1, 125, known=2, collected=2, revision="correction")
        ledger = ledger_with(self.base, self.latest, corrected)
        link = ledger.events()[7]
        link.recorded_at = "2026-01-03T00:00:00.000000001Z"
        with self.assertRaisesRegex(ValueError, "Missing metric receipt"):
            metric_samples_from_ledger(ledger, use_recorded_receipts=True, **self.query)
        later = dict(self.query, cutoff="2026-01-03T09:00:00.000000001+09:00")
        samples = metric_samples_from_ledger(ledger, use_recorded_receipts=True, **later)
        self.assertEqual(samples[-1].recorded_at, link.recorded_at)
        result = self.host.compare(*samples, **later)
        self.assertEqual(result.output["difference"], "-15")
        self.assertEqual(comparison_observations(result, samples, **later).checked_observations()[0],
                         corrected.evidence.checked_observation())
        link.record_id = "unknown-point"
        with self.assertRaisesRegex(ValueError, "Missing metric receipt"):
            metric_samples_from_ledger(ledger, use_recorded_receipts=True, **later)

    def test_out_of_scope_points_and_future_registrations_do_not_open_receipts(self):
        for index in (6, 8):
            ledger = ledger_with(self.base, self.latest, self.host.sample(1, 120), self.host.sample(6, 0))
            ledger.events()[index].recorded_at = day(4)
            ledger.events()[7].payload = None
            ledger.events()[10].payload = None
            samples = metric_samples_from_ledger(ledger, use_recorded_receipts=True, **self.query)
            self.assertEqual(self.host.compare(*samples).output["difference"], "5")
            with self.assertRaises(ValueError):
                metric_samples_from_ledger(ledger, use_recorded_receipts=True, **dict(self.query, cutoff=day(4)))

    def test_reject_partial_and_reinterpreted_receipts_even_on_a_valid_ledger(self):
        for change in (
            {"receipt_id": "0" * 64}, {"point_fingerprint": "1" * 64}, {"contract": "other"},
            {"receipt": self.base.evidence.receipt}, {"collection_receipt": self.base.collection_receipt},
            {"execution_authority_issued": True}, {"host_note": "private-path"},
        ):
            ledger = ledger_with(self.base, self.latest)
            ledger.events()[4].payload.update(change)
            with self.subTest(field=next(iter(change))), self.assertRaises(ValueError):
                metric_samples_from_ledger(ledger, use_recorded_receipts=True, **self.query)
        ledger = ledger_with(self.base)
        ledger.events()[2].payload["metric"] = "other"
        with self.assertRaisesRegex(ValueError, "Recorded receipt"):
            metric_samples_from_ledger(ledger, use_recorded_receipts=True, **dict(self.query, metric="other"))
        ledger = ledger_with(self.base)
        ledger.events()[0].payload["claim"] = "Changed after registration"
        with self.assertRaises(ValueError):
            metric_samples_from_ledger(ledger, use_recorded_receipts=True, **self.query)

    def test_do_not_register_ambiguous_or_mislinked_points(self):
        for point in (None, {}, dict(self.base.point, point_id=" trailing "), dict(self.base.point, metric=""),
                      dict(self.base.point, evidence_id="elsewhere"), dict(self.base.point, extra="private-path"),
                      dict(self.base.point, value=False), dict(self.base.point, value=105.01)):
            with self.subTest(point=point), self.assertRaises(ValueError):
                metric_ledger_records(replace(self.base, point=point))
        for item in (None, replace(self.base, recorded_at=day(2)), replace(self.base, evidence=None),
                     replace(self.base, collection_receipt=self.latest.collection_receipt)):
            with self.assertRaises(ValueError):
                metric_ledger_records(item)

    def test_do_not_store_a_link_for_local_only_or_unapproved_observations(self):
        evidence = self.base.evidence
        for restricted in (True, False):
            output = deepcopy(evidence.output)
            receipt = deepcopy(evidence.receipt)
            if restricted:
                output["license_policy"] = "Entitlement:sample"
                receipt["output_id"] = fingerprint(output)
            else:
                receipt.pop("observation_fields")
                receipt.pop("observation_id")
            private = Outcome(receipt, output, fingerprint(receipt))
            with self.assertRaises(PermissionError):
                metric_ledger_records(replace(self.base, evidence=private))
            ledger = ledger_with(self.base)
            ledger.events()[0].payload = output
            ledger.events()[1].payload.update(receipt=receipt, receipt_id=private.receipt_id)
            with self.assertRaises(PermissionError):
                metric_samples_from_ledger(ledger, use_recorded_receipts=True, **self.query)

    def test_ledger_and_query_checks_apply_before_receipt_replay(self):
        ledger = ledger_with(self.base, self.latest)
        for options in ({}, {"resolve": None}, {"resolve": False}, {"use_recorded_receipts": 1},
                        {"use_recorded_receipts": "true"}, {"use_recorded_receipts": True, "resolve": self.fail}):
            with self.subTest(options=options), self.assertRaises(TypeError):
                metric_samples_from_ledger(ledger, **self.query, **options)
        with self.assertRaises(ValueError):
            metric_samples_from_ledger(ledger, use_recorded_receipts=True, **dict(self.query, cutoff=day(1)))
        ledger.events.assert_not_called()
        ledger.verify.assert_not_called()
        ledger.verify.return_value["fingerprint"] = "another head"
        with self.assertRaisesRegex(ValueError, "Ledger changed"):
            metric_samples_from_ledger(ledger, use_recorded_receipts=True, **self.query)


if __name__ == "__main__":
    unittest.main()
