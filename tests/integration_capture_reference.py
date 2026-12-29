"""Exercise the same DataGround and investment host dependencies as integration_stored_capture.py."""

from dataclasses import asdict
from functools import partial
import json
import sys
import tempfile
import unittest
from unittest.mock import Mock

from app.services.artifact_json_preview import field_selection
from capture_evidence_verifier import verify_capture_artifact_link
from investment_intelligence.adapters.dataground import DataGroundEvidenceAdapter
from investment_intelligence.data_entitlement import (
    DataEntitlement, register_data_entitlement, require_data_entitlement,
)
from investment_intelligence.ledger import InvestmentLedger

import integration_stored_capture
from palamedes_observe import fingerprint
from palamedes_sdk.capture_reference import capture_for_quant, quant_from_reference
from palamedes_sdk.dataground_artifacts import StoredArtifactCheck
from palamedes_sdk.modules import Outcome


class ReferenceHostTests(unittest.TestCase):
    def setUp(self):
        host = self.host = integration_stored_capture.StoredArtifactHostTests()
        self.addCleanup(host.doCleanups)
        host.setUp()
        if not sys.platform.startswith("linux"):
            host.store("report.txt", "text/plain", b"inventory report: 100 tonnes")
            host.fields = None
        self.saved = {}
        self.link = Mock(wraps=verify_capture_artifact_link)
        self.read = Mock(wraps=host.reader.verify)
        self.check = StoredArtifactCheck(
            partial(self.read, budget=host.budget),
            partial(field_selection, host.fields) if host.fields else None,
        )

    def publish(self):
        host = self.host

        def store(identity, source, row):
            self.saved[identity] = json.dumps([asdict(source), row])

        message = capture_for_quant(host.capture, host.artifact, host.row, verify_link=self.link,
                                    record=host.records.append, store=store)
        self.assertFalse(self.read.called)
        return json.loads(json.dumps(message))

    def convert(self, message, **kwargs):
        host = self.host

        def resolve(key):
            source, row = json.loads(self.saved[key])
            return Outcome(**source), row

        def adapter(*args, **options):
            host.calls.append("quant")
            return DataGroundEvidenceAdapter.from_capture(*args, **options)

        return quant_from_reference(message, resolve=resolve, cutoff=host.cutoff, record=host.records.append,
                                    from_capture=adapter, stored_artifact=self.check, **kwargs)

    def test_reopened_capture_reaches_planning_and_modified_bytes_block_reuse(self):
        host = self.host
        message = self.publish()
        outcome, parent = self.convert(message)
        self.assertEqual([parent, outcome.receipt], host.records)
        self.assertEqual(host.budget.bytes_read, host.path.stat().st_size)
        if host.fields:
            self.assertIn("registered_fields_at_stored_record_index", outcome.receipt["input_checks"])
        host.plan(outcome)
        data = host.path.read_bytes()
        changed = data.replace(b"100", b"101")
        self.assertNotEqual(data, changed)
        self.assertEqual(len(data), len(changed))
        host.path.write_bytes(changed)
        with self.assertRaisesRegex(ValueError, "Stored bytes"):
            self.convert(message)
        self.assertEqual((self.link.call_count, self.read.call_count, host.calls), (1, 2, ["quant"]))
        self.assertEqual(host.records[-1]["status"], "rejected")

    def test_a_saved_reference_does_not_keep_a_grant_alive(self):
        host = self.host
        item = DataEntitlement(
            provider="demo", dataset_id="inventory", license_document_reference="fixture",
            license_document_sha256=fingerprint("fixture"), effective_at="2026-01-01T00:00:00Z",
            registered_at="2026-01-02T00:00:00Z", expires_at="2026-02-01T00:00:00Z",
            permitted_purposes=("automated_research",), raw_retention_allowed=True,
            derived_display_allowed=False, redistribution="prohibited", verified_by="fixture",
        )
        host.capture["license_policy"] = f"entitlement:{item.entitlement_id}"
        with tempfile.TemporaryDirectory() as temporary:
            ledger = InvestmentLedger(temporary)
            register_data_entitlement(ledger, item)
            message = self.publish()
            use = dict(provider="demo", dataset_id="inventory", purpose="automated_research",
                       as_of="2026-01-05T00:00:00Z")
            authorize = Mock(wraps=partial(require_data_entitlement, ledger))
            outcome, parent = self.convert(message, use=use, require_entitlement=authorize)
            with self.assertRaises(ValueError):
                outcome.export_observation(parents=[parent])
            use["as_of"] = item.expires_at
            with self.assertRaises(PermissionError):
                self.convert(message, use=use, require_entitlement=authorize)
            self.assertEqual((authorize.call_count, self.read.call_count, host.calls), (2, 1, ["quant"]))
            self.assertNotIn(item.entitlement_id, str([message, host.records]))
