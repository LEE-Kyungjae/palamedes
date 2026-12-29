"""File delivery checks with deterministic host responses. See integration_stored_capture.py."""

import hashlib
import json
import unittest
from copy import deepcopy

from palamedes_observe import fingerprint
from palamedes_sdk.dataground_artifacts import StoredArtifactCheck, bind_file_delivery
from palamedes_sdk.evidence_modules import capture_to_quant
import test_module_contract


COMMITTED = "2026-01-03T00:06:00Z"


def selected(row):
    def field(key):
        raw = json.dumps(row[key], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return {"name": key, "path": "$." + key, "expected_sha256": hashlib.sha256(raw.encode()).hexdigest()}

    return {"record_index": 1, "fields": [field(k) for k in ("symbol", "claim", "value", "unit",
                                                              "event_time", "known_at")]}


class StoredCaptureTests(unittest.TestCase):
    def test_join_requires_same_file_and_does_not_expose_the_delivery_connection(self):
        reference = {key: self.delivery[key] for key in ("storage_uri", "checksum", "source_capture_id")}
        reference.update(crawl_run_id="run")
        manifest = dict(self.delivery, crawl_run_id="run", connection_id="private", source_id="demo")
        result = bind_file_delivery(reference, manifest)
        self.assertEqual(result["size_bytes"], self.delivery["size_bytes"])
        self.assertEqual(result["source_id"], "demo")
        for key in ("connection_id", "source_local_path"):
            self.assertNotIn(key, result)
        for key in ("storage_uri", "checksum", "source_capture_id", "transfer_status", "crawl_run_id"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                bind_file_delivery(reference, dict(manifest, **{key: "other"}))

    def test_record_mode_cannot_waive_file_identity_or_a_negative_link_verdict(self):
        self.capture["record_index"] = 1
        record = dict(self.row, _source_artifacts=[deepcopy(self.delivery)])
        for change in ({"_record_index": 0}, {"_source_capture_id": "other"},
                       {"_source_artifacts": []}, {"_source_artifacts": [dict(self.delivery, checksum="other")]}):
            bad = dict(record, **change)
            self.capture["content_hash"] = fingerprint(bad)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.convert(capture_record=bad)
        self.capture["content_hash"] = fingerprint(record)
        with self.assertRaisesRegex(ValueError, "Unverified capture"):
            self.convert(capture_record=record, verify_link=lambda **kw: dict(linked=False))
        self.assertEqual((self.reads, self.conversions), ([], []))
        self.convert(capture_record=record)
        self.assertEqual(len(self.reads), 1)

    def setUp(self):
        self.row = dict(symbol="COPPER", claim="재고 100톤", event_time="2026-01-01T00:00:00Z",
                        known_at="2026-01-02T00:00:00Z", value=100, unit="tonne",
                        quality_status="curated", _record_index=1, _source_capture_id="demo-1")
        self.delivery = dict(storage_uri="file:///private/sample.json", file_name="sample.json",
                             content_type="application/json; charset=utf-8", source_capture_id="demo-1",
                             checksum="sha256:" + "a" * 64, size_bytes=600, transfer_status="delivered",
                             uploaded_at="2026-01-03T00:05:30Z", metadata_committed_at=COMMITTED,
                             source_local_path="original/path", record_index=1)
        self.capture = dict(source_capture_id="demo-1", source_id="demo", captured_at="2026-01-03T00:05:00Z",
                            content_hash=self.delivery["checksum"], artifact_manifest=[self.delivery])
        self.reads, self.conversions, self.receipts = [], [], []
        self.selector = selected
        self.result = dict(verified=True, scope="stored_bytes_against_registered_metadata", status="verified",
                           is_pdf=False, expected_sha256="a" * 64, sha256="a" * 64, size_bytes=600,
                           expected_size_bytes=600, storage_uri=self.delivery["storage_uri"],
                           content_preview={"text": "DO NOT COPY"},
                           json_field_evidence={
                               "record_index": 1, "status": "available",
                               "scope": "registered_fields_at_stored_record_index",
                               "fields": [dict(name=f["name"], path=f["path"], status="available",
                                               matches_staging_value=True, value_preview="DO NOT COPY")
                                          for f in selected(self.row)["fields"]],
                           })

    def read(self, artifact, *, max_chars, json_selection):
        self.assertEqual(max_chars, 0)
        self.assertNotIn("source_local_path", artifact)
        self.reads.append((artifact, json_selection))
        return self.result

    def convert(self, **overrides):
        def adapter(*args, **kwargs):
            self.conversions.append(args)
            return test_module_contract.CaptureTests.from_capture(*args, **kwargs)

        options = dict(cutoff=COMMITTED, from_capture=adapter,
                       verify_link=test_module_contract.CaptureTests.verify_link, record=self.receipts.append,
                       stored_artifact=StoredArtifactCheck(self.read, self.selector))
        return capture_to_quant(self.capture, self.delivery, self.row, **{**options, **overrides})

    def test_project_file_metadata_and_use_the_later_availability_time(self):
        outcome = self.convert()
        packet = outcome.export_observation(parents=self.receipts[:-1])
        self.assertEqual(self.reads[0][1], selected(self.row))
        self.assertEqual(self.reads[0][0]["mime_type"], "application/json")
        self.assertEqual(outcome.output["collected_at"], COMMITTED)
        self.assertEqual(packet["receipt"]["input_checks"], [
            "stored_bytes_against_registered_metadata", "registered_fields_at_stored_record_index"])
        self.assertNotIn("DO NOT COPY", str([self.receipts, outcome, self.conversions]))
        self.assertNotIn("sample.json", str(packet))
        self.assertNotIn("original/path", str([outcome, packet]))

    def test_no_storage_access_before_link_cutoff_or_license_check(self):
        for options in ({"cutoff": "2026-01-03T09:05:59+09:00"}, {"stored_artifact": None},
                        {"verify_link": lambda **kw: dict(linked=False)}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.convert(**options)
        self.capture["license_policy"] = "entitlement:local"
        with self.assertRaises(PermissionError):
            self.convert()
        use = dict(provider="demo", dataset_id="inventory", purpose="research", as_of=COMMITTED)
        expired = dict(entitlement_id="local", provider="demo", dataset_id="inventory",
                       registered_at="2026-01-01T00:00:00Z", effective_at="2026-01-01T00:00:00Z",
                       expires_at=COMMITTED, permitted_purposes=["research"])
        with self.assertRaises(PermissionError):
            self.convert(use=use, require_entitlement=lambda **kw: expired)
        with self.assertRaisesRegex(PermissionError, "availability"):
            self.convert(use=dict(use, as_of="2026-01-03T00:05:59Z"), require_entitlement=lambda **kw: expired)
        self.assertEqual((self.reads, self.conversions), ([], []))
        outcome = self.convert(use=use, require_entitlement=lambda **kw: dict(expired, expires_at=None))
        self.assertEqual(len(self.reads), 1)
        with self.assertRaises(ValueError):
            outcome.export_observation(parents=self.receipts[-2:-1])

    def test_delivery_cannot_hide_late_publication_or_invalid_capture_times(self):
        for change in ({"symbol": ""}, {"claim": None}, {"known_at": "2026-01-03T00:05:30Z"}):
            original = self.row
            self.row = dict(original, **change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.convert()
            self.row = original
        self.capture.update(captured_at="2026-01-03T01:00:00Z", collected_at="2026-01-03T00:05:00Z")
        with self.assertRaisesRegex(ValueError, "cutoff"):
            self.convert()
        self.assertEqual((self.reads, self.conversions), ([], []))

    def test_partial_or_conflicting_delivery_is_not_a_metadata_fallback(self):
        for key, value in (("transfer_status", "pending"), ("file_name", ""), ("size_bytes", 0),
                           ("size_bytes", True), ("metadata_committed_at", ""),
                           ("metadata_committed_at", "2026-01-03T00:04:00Z"), ("checksum_algorithm", "none")):
            with self.subTest(key=key, value=value):
                before = deepcopy(self.delivery)
                self.delivery[key] = value
                with self.assertRaises(ValueError):
                    self.convert()
                self.delivery.clear()
                self.delivery.update(before)
        self.row["_source_artifacts"] = [dict(self.delivery, size_bytes=601)]
        with self.assertRaises(ValueError):
            self.convert()
        self.row["_source_artifacts"] = [dict(self.delivery, transfer_status="failed")]
        with self.assertRaises(ValueError):
            self.convert()
        self.assertEqual((self.reads, self.conversions), ([], []))

    def test_incomplete_selector_is_rejected_before_reading(self):
        selection = selected(self.row)
        fields = selection["fields"]
        for invalid in (None, {}, dict(selection, record_index=True), dict(selection, record_index=2),
                        dict(selection, fields=fields[:-1]), dict(selection, fields=fields + fields),
                        selected(dict(self.row, value=101)), dict(selection, fields=[None])):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.convert(stored_artifact=StoredArtifactCheck(self.read, lambda _: invalid))
        with self.assertRaises(ValueError):
            self.convert(stored_artifact=StoredArtifactCheck(self.read))
        self.assertEqual((self.reads, self.conversions), ([], []))

    def test_reader_verdict_must_match_the_exact_artifact_and_all_fields(self):
        original = self.result
        json_part = original["json_field_evidence"]
        fields = json_part["fields"]
        for changes in [dict(verified=1), dict(status="missing"), dict(scope="unknown"),
                        dict(storage_uri="other"), dict(size_bytes=True), dict(expected_size_bytes=590),
                        dict(sha256="b" * 64), dict(expected_sha256="c" * 64), dict(is_pdf=True)]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.result = dict(original, **changes)
                self.convert()
        for bad in [None, {}, dict(json_part, scope="wrong"), dict(json_part, record_index=True),
                    dict(json_part, fields=fields[:-1]), dict(json_part, fields=list(reversed(fields))),
                    *[dict(json_part, fields=[dict(fields[0], **edit), *fields[1:]]) for edit in (
                        dict(path="$.wrong"), dict(name="wrong"), dict(matches_staging_value=1),
                        dict(matches_staging_value=False), dict(status="missing"))]]:
            with self.subTest(json_evidence=bad), self.assertRaises(ValueError):
                self.result = dict(original, json_field_evidence=bad)
                self.convert()
        self.assertEqual(self.conversions, [])
        self.assertNotIn("DO NOT COPY", str(self.receipts))

    def test_pdf_must_pass_header_and_cannot_claim_row_verification(self):
        self.delivery.update(file_name="sample.pdf", content_type="application/pdf")
        self.result.update(is_pdf=True, pdf_header_valid=False)
        self.selector = None
        with self.assertRaises(ValueError):
            self.convert()
        self.result["pdf_header_valid"] = True
        outcome = self.convert()
        self.assertEqual(outcome.receipt["input_checks"], ["stored_bytes_against_registered_metadata"])
        self.assertIsNone(self.reads[-1][1])
