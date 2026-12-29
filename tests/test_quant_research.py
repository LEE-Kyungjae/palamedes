"""Exercise the same comparison cases with portable fixtures and optional host adapters."""

import json
import unittest
from copy import deepcopy
from decimal import Inexact, localcontext
from types import SimpleNamespace

import test_module_contract
from palamedes_observe import fingerprint
from palamedes_sdk.evidence_modules import capture_to_quant
from palamedes_sdk.modules import ObservationSet, Outcome
from palamedes_sdk.quant_planning import comparison_context
from palamedes_sdk.quant_research import (
    MetricSample, compare_quant_observations, comparison_observations, metric_samples_from_ledger,
    verify_quant_comparison,
)


def day(n):
    return f"2026-01-{n:02}T00:00:00Z"


class QuantComparisonCases:
    def test_comparison_context_keeps_the_cutoff_and_calculation_out_of_observations(self):
        samples = [self.base, self.latest, self.late]
        report = self.compare(*samples)
        pair = comparison_observations(report, samples, **self.query)
        text = comparison_context(report, iter(samples), evidence=pair, **self.query)
        data = json.loads(text)
        self.assertEqual(data["contract"], "palamedes-quant-context/1")
        self.assertEqual(data["comparison_receipt_id"], report.receipt_id)
        self.assertEqual(data["calculation"], {"method": "current - baseline", "difference": "5",
                                                "direction": "increase"})
        self.assertEqual(data["cutoff"], self.query["cutoff"])
        self.assertEqual(data["limitations"], report.output["limitations"])
        self.assertFalse(data["execution_authority_issued"])
        for key, sample in (("baseline", self.base), ("current", self.latest)):
            value = sample.evidence.output
            self.assertEqual(data[key], {"event_time": value["event_time"], "evidence_id": value["evidence_id"],
                                         "value": str(value["value"])})
        self.assertEqual(set(data), {"contract", "comparison_receipt_id", "baseline", "current",
                                     "calculation", "metric", "subject", "unit", "currency", "cutoff",
                                     "limitations", "execution_authority_issued"})
        self.assertNotIn("private-path", text)
        self.assertNotIn(self.late.point["evidence_id"], text)
        self.assertNotIn("difference", json.dumps(pair.to_dict()))
        self.assertEqual(comparison_context(report, reversed(samples), evidence=pair, **self.query), text)
        with self.assertRaises(ValueError):
            comparison_context(report, samples, evidence=ObservationSet(pair.observations[::-1]), **self.query)
        with self.assertRaises(ValueError):
            comparison_context(report, samples, evidence=None, **self.query)
        updated = dict(self.query, cutoff=day(4))
        with self.assertRaises(ValueError):
            comparison_context(self.compare(*samples, **updated), samples, evidence=pair, **updated)
        report.output["difference"] = "4"
        with self.assertRaises(ValueError):
            comparison_context(report, samples, evidence=pair, **self.query)

    def test_late_ledger_registration_cannot_change_a_prior_claim_or_receipt(self):
        at = "2026-01-03T00:00:00.000000001Z"
        sample = self.sample(1, 125, known=2, collected=2, revision="corrected")
        correction = MetricSample(sample.point, sample.evidence, sample.collection_receipt, at)
        original = self.compare(self.base, self.latest)
        series = [self.base, self.latest, correction]
        self.assertEqual(self.compare(*series), original)
        pair = comparison_observations(original, series, **self.query)
        self.assertEqual(pair.checked_observations()[0], self.base.evidence.checked_observation())
        later = dict(self.query, cutoff="2026-01-02T19:00:00.0000000010-05:00")
        report = self.compare(*series, **later)
        self.assertEqual(report.output["difference"], "-15")
        pair = comparison_observations(report, series, **later)
        self.assertEqual(pair.checked_observations()[0], correction.evidence.checked_observation())
        with self.assertRaises(ValueError):
            verify_quant_comparison(report, series, **self.query)

    def test_metric_timestamps_must_match_evidence_at_full_precision(self):
        for field in ("event_time", "known_at", "collected_at"):
            altered = deepcopy(self.latest)
            altered.point[field] = "2026-01-02T00:00:00.000000001Z"
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.compare(self.base, altered)

    def test_future_revisions_and_other_dates_cannot_change_historical_receipts(self):
        original = self.compare(self.base, self.latest)
        later = self.compare(self.base, self.sample(3, 90), self.latest, self.late, self.sample(10, 101))
        self.assertEqual(later, original)
        verify_quant_comparison(original, [self.late, self.base, self.latest], **self.query)
        inconsistent = deepcopy(self.latest)
        inconsistent.point["collected_at"] = day(4)
        with self.assertRaisesRegex(ValueError, "times"):
            self.compare(self.base, self.latest, inconsistent)

    def sample(self, event, value, *, known=None, collected=None, revision="first", unit="tonne",
               currency="", source_id="inventory", symbol="COPPER", metric="stock"):
        known = known or event
        collected = collected or known
        row = dict(symbol=symbol, value=value, unit=unit, currency=currency, revision=revision,
                   event_time=day(event), known_at=day(known), quality_status="curated",
                   claim=f"Inventory was {value} {unit}.", transformation_lineage=["inventory/1", metric])
        digest = fingerprint(row)
        row["source_capture_id"] = capture_id = f"capture-{digest[:16]}"
        artifact = dict(source_capture_id=capture_id, storage_uri="local://private-path", checksum=digest)
        capture = dict(source_id=source_id, source_capture_id=capture_id, content_hash=digest,
                       captured_at=day(collected), artifact_manifest=[artifact])
        receipts = []
        outcome = capture_to_quant(capture, artifact, row, cutoff=day(20), verify_link=self.verify_link,
                                   from_capture=self.from_capture, record=receipts.append)
        point = self.make_point(metric=metric, subject=symbol, unit=unit, value=value,
                                event_time=day(event), known_at=day(known), collected_at=day(collected),
                                evidence_id=outcome.output["evidence_id"], revision=revision)
        return MetricSample(point, outcome, receipts[0])

    def setUp(self):
        self.records = []
        self.query = dict(metric="stock", subject="COPPER", baseline_at=day(1), current_at=day(2), cutoff=day(3))
        self.base = self.sample(1, 105)
        self.latest = self.sample(2, 110)
        self.late = self.sample(1, 125, known=2, collected=4, revision="revised")

    def compare(self, *samples, **overrides):
        return compare_quant_observations(samples, **dict(self.query, **overrides), record=self.records.append)

    def test_export_replays_once_and_preserves_only_the_selected_source_claims(self):
        samples = [self.latest, self.late, self.base, self.latest]
        for cutoff, baseline, excluded in [(day(3), self.base, self.late), (day(4), self.late, self.base)]:
            query = dict(self.query, cutoff=cutoff)
            result = self.compare(*samples, **query)
            with self.assertRaises(ValueError):
                result.checked_observation()
            pair = comparison_observations(result, iter(samples), **query)
            wire = json.dumps(pair.to_dict())
            for private in (excluded.point["evidence_id"], "private-path", "difference", "transformation_lineage"):
                self.assertNotIn(private, wire)
            restored = ObservationSet.from_dict(json.loads(wire))
            self.assertEqual(restored.checked_observations("quant"),
                             [source.evidence.checked_observation("quant") for source in (baseline, self.latest)])
            self.assertEqual(restored.receipts(), [baseline.collection_receipt, baseline.evidence.receipt,
                                                    self.latest.collection_receipt, self.latest.evidence.receipt])
            with self.assertRaises(ValueError):
                comparison_observations(result, samples, **dict(query, cutoff=day(5)))

    def test_export_rejects_modified_restricted_and_mislinked_evidence(self):
        result = self.compare(self.base, self.latest)
        wrong_source = MetricSample(self.base.point, self.base.evidence, self.latest.collection_receipt)
        with self.assertRaises(ValueError):
            comparison_observations(result, [wrong_source, self.latest], **self.query)
        data = dict(self.base.evidence.output, license_policy="entitlement:fixture")
        receipt = dict(self.base.evidence.receipt, output_id=fingerprint(data))
        private = MetricSample(self.base.point, Outcome(receipt, data, fingerprint(receipt)),
                               self.base.collection_receipt)
        with self.assertRaises(PermissionError):
            comparison_observations(result, [private, self.latest], **self.query)
        result.output["difference"] = "6"
        with self.assertRaises(ValueError):
            comparison_observations(result, [self.base, self.latest], **self.query)

    def test_exclude_a_published_revision_collected_after_cutoff(self):
        samples = [self.base, self.latest, self.late]
        result = self.compare(*samples)
        self.assertEqual(result.output["baseline"]["value"], 105)
        self.assertEqual(result.output["current"]["value"], 110)
        self.assertEqual(result.output["difference"], "5")
        self.assertEqual(result.output["direction"], "increase")
        self.assertEqual(result.output["baseline"]["source_id"], "inventory")
        self.assertEqual(result.output["current"]["event_time"], day(2))
        self.assertEqual(result.receipt["evidence_ids"], [self.base.point["evidence_id"],
                                                          self.latest.point["evidence_id"]])
        self.assertEqual(result.receipt["terms"], ["Point-in-Time Analysis"])
        self.assertTrue(result.output["limitations"])
        self.assertFalse(result.output["execution_authority_issued"])
        for private in ("private-path", "receipt_id", "terms", "workflow", "transformation_lineage",
                        self.late.point["evidence_id"]):
            self.assertNotIn(private, json.dumps(result.output))
        self.assertNotIn("observation_id", result.receipt)
        self.assertEqual(self.compare(*reversed(samples)), result)
        verify_quant_comparison(result, samples, **self.query)
        updated = self.compare(*samples, cutoff="2026-01-04T09:00:00+09:00")
        self.assertEqual(updated.output["baseline"]["revision"], "revised")
        self.assertEqual(updated.output["baseline"]["value"], 125)
        self.assertEqual(updated.output["difference"], "-15")
        self.assertEqual(updated.output["direction"], "decrease")

    def test_missing_baseline_is_never_replaced_by_a_different_date(self):
        for samples in ((self.late, self.latest), (self.base,), (), (self.latest, self.sample(3, 120))):
            with self.assertRaisesRegex(ValueError, "No verified"):
                self.compare(*samples)
            self.assertEqual(self.records[-1]["status"], "rejected")
        for changes in ({"cutoff": day(1)}, {"baseline_at": day(2)}, {"current_at": "2026-01-02"}):
            with self.assertRaises(ValueError):
                self.compare(self.base, self.latest, **changes)

    def test_mixed_series_unit_source_and_ambiguous_revisions_are_rejected(self):
        for change in ({"metric": "production"}, {"symbol": "IRON"}, {"source_id": "other"},
                       {"unit": "kg"}, {"currency": "EUR"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.compare(self.base, self.sample(2, 110, **change))
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            self.compare(self.base, self.latest, self.sample(2, 111, revision="conflict"))
        self.assertEqual(self.compare(self.base, self.latest, self.latest),
                         self.compare(self.base, self.latest))
        changed = deepcopy(self.latest)
        changed.point["point_id"] = self.base.point["point_id"]
        with self.assertRaisesRegex(ValueError, "same metric point"):
            self.compare(self.base, changed)

    def test_point_must_match_source_and_replay_detects_changes(self):
        for key, replacement in (("value", 100), ("value", True), ("unit", "kg"), ("revision", "other"),
                                 ("evidence_id", "unknown"), ("known_at", day(3)),
                                 ("collected_at", day(3)), ("event_time", day(1))):
            sample = deepcopy(self.latest)
            sample.point[key] = replacement
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.compare(self.base, sample)
        sample = deepcopy(self.latest)
        sample.collection_receipt["evidence_ids"][0] = "changed"
        with self.assertRaisesRegex(ValueError, "chain"):
            self.compare(self.base, sample)
        result = self.compare(self.base, self.latest)
        altered = dict(result.output, difference="999")
        receipt = dict(result.receipt, output_id=fingerprint(altered))
        with self.assertRaisesRegex(ValueError, "series and cutoff"):
            verify_quant_comparison(Outcome(receipt, altered, fingerprint(receipt)),
                                    [self.base, self.latest], **self.query)

    def test_zero_and_decimal_changes_are_reported_in_source_units(self):
        result = self.compare(self.sample(1, 0), self.sample(2, 0))
        self.assertEqual(result.output["direction"], "unchanged")
        self.assertEqual(result.output["difference"], "0")
        result = self.compare(self.sample(1, 0.1), self.sample(2, 0.3))
        self.assertEqual(result.output["difference"], "0.2")

    def test_mixed_numeric_representations_use_the_same_decimal_order_for_direction(self):
        large = 10 ** 23
        for first, last, difference, direction in (
            (1e23, large, "0", "unchanged"),
            (1e23, large - 1, "-1", "decrease"),
            (large - 1, 1e23, "1", "increase"),
            (int(1e23), 1e23, str(large - int(1e23)), "increase"),
            (0, -0.0, "0", "unchanged"),
        ):
            with self.subTest(first=first, last=last):
                samples = self.sample(1, first), self.sample(2, last)
                result = self.compare(*samples)
                self.assertEqual((result.output["difference"], result.output["direction"]), (difference, direction))
                verify_quant_comparison(result, samples, **self.query)

    def test_point_matches_the_decimal_record_even_when_binary_equality_disagrees(self):
        sample = self.sample(1, 1e23)
        sample.point["value"] = int(1e23)
        with self.assertRaisesRegex(ValueError, "measured numeric value"):
            self.compare(sample, self.latest)
        sample.point["value"] = 10 ** 23
        accepted = self.compare(sample, self.latest)
        self.assertEqual(accepted.output["difference"], str(110 - 10 ** 23))
        self.assertIsInstance(accepted.output["baseline"]["value"], float)

    def test_comparison_is_independent_of_the_hosts_decimal_limits(self):
        samples = self.sample(1, 1e-22), self.sample(2, 1e22)
        expected = self.compare(*samples)
        with localcontext() as context:
            context.prec, context.Emin, context.Emax = 3, -10, 10
            context.traps[Inexact] = True
            actual = self.compare(*samples)
            verify_quant_comparison(actual, samples, **self.query)
            self.assertEqual((context.prec, context.Emin, context.Emax), (3, -10, 10))
        self.assertEqual(actual, expected)
        self.assertEqual(actual.output["difference"], "9" * 22 + "." + "9" * 22)

    def test_invalid_queries_do_not_open_a_ledger_or_consume_a_series(self):
        ledger = SimpleNamespace(events=self.fail, verify=self.fail)

        def observations():
            self.fail("Unexpected sample read")
            yield self.base

        for invalid in ({"baseline_at": day(2)}, {"current_at": day(4)}, {"cutoff": day(1)},
                        {"baseline_at": "yesterday"}, {"subject": " "}, {"metric": None}):
            query = dict(self.query, **invalid)
            with self.subTest(change=invalid):
                with self.assertRaises(ValueError):
                    metric_samples_from_ledger(ledger, self.fail, **query)
                with self.assertRaises(ValueError):
                    compare_quant_observations(observations(), **query, record=self.records.append)
                self.assertEqual(self.records[-1]["status"], "rejected")

    @staticmethod
    def _ledger_rows(*samples):
        events = []
        for sample in samples:
            point = deepcopy(sample.point)
            events.extend([
                SimpleNamespace(event_type="evidence.registered", record_id=point["evidence_id"],
                                payload=deepcopy(sample.evidence.output), recorded_at=day(3)),
                SimpleNamespace(event_type="metric.observed", record_id=point["point_id"],
                                payload=point, recorded_at=day(3), event_hash="head"),
            ])
        return SimpleNamespace(events=lambda: events, verify=lambda: dict(
            valid=True, events=len(events), fingerprint="head"))

    def test_all_eligible_ledger_links_are_checked_before_first_resolution(self):
        later = "2026-01-03T00:00:00.000000001Z"
        for field, value in (("event_time", day(5)), ("known_at", later), ("collected_at", later),
                             ("unit", "kg"), ("revision", "new"), ("evidence_id", "missing"),
                             ("value", 111), ("value", False)):
            for index in (-1, -2):
                ledger = self._ledger_rows(self.base, self.latest)
                ledger.events()[index].payload[field] = value
                with self.subTest(field=field, index=index), self.assertRaises(ValueError):
                    metric_samples_from_ledger(ledger, self.fail, **self.query)
        ledger = self._ledger_rows(self.base, self.latest)
        for item in ledger.events()[-2:]:
            item.payload["known_at"] = day(1)
        with self.assertRaisesRegex(ValueError, "times"):
            metric_samples_from_ledger(ledger, self.fail, **self.query)

    def test_resolution_uses_frozen_points_and_independent_results(self):
        ledger = self._ledger_rows(self.late, self.base, self.latest, self.sample(6, 200))
        ledger.events()[5].payload["known_at"] = "2026-01-02T09:00:00.000000000+09:00"
        refs = {s.point["evidence_id"]: deepcopy((s.evidence, s.collection_receipt)) for s in (self.base, self.latest)}
        seen = []

        def resolve(key):
            # A host may recycle mutable buffers between reads.
            ledger.events()[5].payload["value"] = 999
            if seen:
                refs[seen[-1]][0].output["value"] = 999
            seen.append(key)
            return refs[key]

        rows = metric_samples_from_ledger(ledger, resolve, **self.query)
        self.assertEqual(seen, list(refs))
        self.assertEqual(self.compare(*rows).output["difference"], "5")
        self.assertEqual([r.recorded_at for r in rows], [day(3)] * 2)

    def test_unregistered_or_mislinked_points_are_not_used(self):
        point = self.base.point
        observed = SimpleNamespace(event_type="metric.observed", record_id=point["point_id"],
                                   payload=point, recorded_at=day(2), event_hash="head")
        registered = SimpleNamespace(event_type="evidence.registered", record_id=point["evidence_id"],
                                     payload=self.base.evidence.output, recorded_at=day(4), event_hash="prior")
        events = [observed]
        ledger = SimpleNamespace(events=lambda: events,
                                 verify=lambda: dict(valid=True, events=len(events), fingerprint="head"))

        def unexpected_read(_):
            self.fail("Must not resolve unlinked or future evidence")

        with self.assertRaisesRegex(ValueError, "Unlinked"):
            metric_samples_from_ledger(ledger, unexpected_read, **self.query)
        events.insert(0, registered)
        self.assertEqual(metric_samples_from_ledger(ledger, unexpected_read, **self.query), ())
        observed.record_id = "other"
        with self.assertRaisesRegex(ValueError, "Unlinked"):
            metric_samples_from_ledger(ledger, unexpected_read, **self.query)

    def test_restricted_observations_cannot_be_published_as_comparisons(self):
        data = dict(self.base.evidence.output, license_policy="entitlement:fixture")
        receipt = dict(self.base.evidence.receipt, output_id=fingerprint(data))
        restricted = Outcome(receipt, data, fingerprint(receipt))
        sample = MetricSample(self.base.point, restricted, self.base.collection_receipt)
        with self.assertRaisesRegex(PermissionError, "Local-only"):
            self.compare(sample, self.latest)
        self.assertEqual(self.records[-1]["status"], "rejected")


class QuantResearchTests(QuantComparisonCases, unittest.TestCase):
    verify_link = staticmethod(test_module_contract.CaptureTests.verify_link)

    @staticmethod
    def from_capture(capture, row, **kwargs):
        result = test_module_contract.CaptureTests.from_capture(capture, row, **kwargs).to_dict()
        result["evidence_id"] = fingerprint(result)
        return SimpleNamespace(to_dict=lambda: result)

    @staticmethod
    def make_point(**kwargs):
        return dict(kwargs, point_id=fingerprint(kwargs))


if __name__ == "__main__":
    unittest.main()
