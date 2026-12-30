"""Check the receiving host's preview separately from the producer's prepared packet."""

import json
import unittest
from copy import deepcopy
from dataclasses import replace
from unittest.mock import Mock

from palamedes_observe import fingerprint
from palamedes_sdk.expert_review import prepare_module_prompt, preview_module_prompt, verify_module_prompt
from palamedes_sdk.modules import run_module, verify_receipt_chain
from palamedes_sdk.review_summary import summarize_module_prompt
from test_expert_review import StageProvider
from test_review_term_limit import REQUEST, TIME, NarrowingProvider, module


class ExecutionPreviewTests(unittest.TestCase):
    def setUp(self):
        self.check = Mock(return_value=True)
        self.execute = Mock(return_value={"status": "reviewed"})
        self.host = replace(module(), execute=self.execute, check_input=self.check)
        self.records = []

    def deliver(self, packet, preview=None, **kwargs):
        return run_module(self.host, REQUEST, {}, prepared_prompt=packet, expected_preview=preview,
                          record=self.records.append, **kwargs)

    def test_shortlisted_diagnostic_review_can_prove_each_exact_prefix(self):
        settings = dict(depth=4, diagnostic=True, term_limit=1, full=True, reserved_calls=2, max_calls=11)
        checkpoints = []
        provider = NarrowingProvider(repair=True)
        packet = prepare_module_prompt(self.host, REQUEST, provider, checkpoint=checkpoints.append, **settings)
        self.assertEqual(provider.calls, "D1 D2 D2b D3 D4 D5 D6 D7 D6b".split())
        for state in [None, *checkpoints]:
            preview = preview_module_prompt(self.host, REQUEST, resume=state, **settings)
            outcome = self.deliver(packet, preview)
            self.assertEqual(outcome.receipt["module_preview_id"], fingerprint(preview))
            self.assertEqual(outcome.receipt["module_prompt_id"], fingerprint(packet))
            self.assertNotIn("guidance", outcome.receipt)
            self.assertNotIn("module_preview_id", self.execute.call_args.args[1])
            verify_receipt_chain([outcome.receipt], outcome.receipt_id)
            saved, expected = json.loads(json.dumps([packet, preview], sort_keys=True))
            summary = summarize_module_prompt(self.host, REQUEST, saved, expected_preview=expected, outcome=outcome)
            self.assertTrue(summary["preview_checked"] and summary["outcome_checked"])
            self.assertFalse(summary["execution_authority_issued"])
            self.assertEqual(summary["selected_terms"], [TIME])
            self.assertEqual(summary["review_stages"], provider.calls)
            self.assertEqual(summary["selected_stage"], "D7")
            self.assertEqual(saved, packet)
            self.assertEqual(expected, preview)
        self.assertEqual(len({r["module_preview_id"] for r in self.records}), 10)
        self.assertEqual(len({r["module_prompt_id"] for r in self.records}), 1)

    def test_wrong_review_fails_before_host_callbacks_even_at_the_same_depth(self):
        checkpoints = []
        opts = dict(depth=2)
        packet = prepare_module_prompt(self.host, REQUEST, StageProvider(), **opts)
        prepare_module_prompt(self.host, REQUEST, StageProvider(repair=True), checkpoint=checkpoints.append, **opts)
        wrong_prefix = preview_module_prompt(self.host, REQUEST, resume=checkpoints[3], **opts)
        self.assertEqual(wrong_prefix["review_resume"]["reused_stages"], list(packet["stages"]))
        expected = preview_module_prompt(self.host, REQUEST, **opts)
        parent = run_module(module(), REQUEST, {}, record=lambda _: None)
        check_parent = Mock(return_value=True)
        self.host = replace(self.host, upstream_domain=parent.receipt["domain"], check_parent=check_parent)
        changed = [preview_module_prompt(self.host, REQUEST, **dict(opts, **update)) for update in
                   (dict(depth=3), dict(diagnostic=True), dict(full=True), dict(term_limit=1))]
        for invalid in [wrong_prefix, *changed, dict(expected, depth=2.0), dict(expected, review_resume={}),
                        dict(expected, calls=None), dict(expected, execution_authority_issued=True), [], {}]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.deliver(packet, invalid, parent=parent)
        with self.assertRaisesRegex(ValueError, "reviewed prompt"):
            self.deliver(None, expected, parent=parent)
        with self.assertRaisesRegex(ValueError, "disabled"):
            self.deliver(packet, expected, parent=parent, enabled=False)
        check_parent.assert_not_called()
        self.check.assert_not_called()
        self.execute.assert_not_called()
        for record in self.records:
            self.assertEqual((record["status"], record["phase"]), ("rejected", "input"))
            self.assertNotIn("module_preview_id", record)
            self.assertNotIn(REQUEST, str(record))

    def test_actual_repair_cost_and_host_reservations_must_fit(self):
        preview = preview_module_prompt(self.host, REQUEST, depth=2, max_calls=6, reserved_calls=2)
        self.assertTrue(preview["calls"]["can_start"])
        self.assertFalse(preview["calls"]["can_cover_repair"])
        short = prepare_module_prompt(self.host, REQUEST, StageProvider(), depth=2)
        repaired = prepare_module_prompt(self.host, REQUEST, StageProvider(repair=True), depth=2)
        self.deliver(short, preview)
        larger = preview_module_prompt(self.host, REQUEST, depth=2, max_calls=8, reserved_calls=2)
        self.deliver(repaired, larger)
        with self.assertRaisesRegex(ValueError, "budget"):
            self.deliver(repaired, preview)
        with self.assertRaisesRegex(ValueError, "budget"):
            verify_module_prompt(self.host, REQUEST, repaired, expected_preview=preview)
        self.assertEqual(self.execute.call_count, 2)

    def test_packet_compatibility_and_execution_evidence_are_distinct(self):
        packet = prepare_module_prompt(self.host, REQUEST, StageProvider(), depth=2)
        preview = preview_module_prompt(self.host, REQUEST, depth=2, max_calls=6)
        different = preview_module_prompt(self.host, REQUEST, depth=2, max_calls=7)
        legacy = self.deliver(packet)
        pinned = self.deliver(packet, preview)
        self.assertNotIn("module_preview_id", legacy.receipt)
        self.assertNotIn("preview_checked", summarize_module_prompt(self.host, REQUEST, packet, outcome=pinned))
        summary = summarize_module_prompt(self.host, REQUEST, packet, expected_preview=different)
        self.assertTrue(summary["preview_checked"])
        self.assertFalse(summary["outcome_checked"])
        for outcome, expected in ((legacy, preview), (pinned, different)):
            with self.assertRaisesRegex(ValueError, "receipt"):
                summarize_module_prompt(self.host, REQUEST, packet, expected_preview=expected, outcome=outcome)
        for bad in (None, "private", "g" * 64, ["a" * 64]):
            receipt = dict(pinned.receipt, module_preview_id=bad)
            with self.assertRaises(ValueError):
                verify_receipt_chain([receipt], fingerprint(receipt))
        orphan = deepcopy(pinned.receipt)
        del orphan["module_prompt_id"]
        with self.assertRaises(ValueError):
            verify_receipt_chain([orphan], fingerprint(orphan))
