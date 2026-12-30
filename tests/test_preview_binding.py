"""A trusted preview is a separate input. Unbound runs never attest to that check."""

from copy import deepcopy
import json
import unittest
from unittest.mock import Mock

from palamedes_observe import fingerprint
from palamedes_planning_brief import (
    generate_planning_brief, preview_planning_prompt, verify_planning_generation, write_generation,
)
from palamedes_sdk.context_binding import context_binding
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.expert_review import prepare_module_prompt, preview_module_prompt, verify_module_prompt
from palamedes_sdk.modules import SourcePolicy
import test_expert_cli
from test_expert_prompt import RecordingProvider
from test_expert_review import StageProvider
from test_observation_set import cite_all, example_set
from test_quant_handoff import cli
from test_review_term_limit import DOMAINS, REQUEST, NarrowingProvider
from test_source_policy import produce


MISSION = {"mission": REQUEST}


class ModulePreviewTests(unittest.TestCase):
    def setUp(self):
        self.adapter = Mock(side_effect=AssertionError("Prompt review must not access source data"))
        self.hosts = ((collection_module(self.adapter), "원본 수집을 검토해"),
                      (quant_module(self.adapter), "백테스트를 검토해"))

    def tearDown(self):
        self.adapter.assert_not_called()

    def test_fresh_preview_binds_request_review_settings_and_host_reservation(self):
        for module, request in self.hosts:
            opts = dict(depth=2, reserved_calls=2, max_calls=6)
            preview = preview_module_prompt(module, request, **opts)
            self.assertEqual(preview["calls"]["minimum"], 6)
            provider = StageProvider()
            saves = []
            for change in (dict(request=request + "!"), dict(depth=3), dict(reserved_calls=1),
                           dict(full=True), dict(diagnostic=True), dict(term_limit=1), dict(max_calls=7)):
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, "expected preview"):
                    prepare_module_prompt(module, invoke=provider, expected_preview=preview, checkpoint=saves.append,
                                          **{"request": request, **opts, **change})
            self.assertEqual((provider.calls, saves), ([], []))
            packet = prepare_module_prompt(module, request, provider, expected_preview=preview, **opts)
            verify_module_prompt(module, request, packet)
            self.assertEqual(provider.calls, preview["review_stages"])
            self.assertNotIn("expected_preview", packet)
            low = dict(opts, max_calls=5)
            with self.assertRaisesRegex(ValueError, "budget"):
                prepare_module_prompt(module, request, self.adapter, **low,
                                      expected_preview=preview_module_prompt(module, request, **low))

    def test_resume_pin_follows_checkpoint_not_stage_count(self):
        for module, request in self.hosts:
            failed, passed = [], []
            for writer, repair in ((failed, True), (passed, False)):
                prepare_module_prompt(module, request, StageProvider(repair=repair), depth=2, checkpoint=writer.append)
            expected = preview_module_prompt(module, request, depth=2, resume=failed[3])
            provider = StageProvider()
            for other in (None, passed[3], failed[2]):
                with self.assertRaisesRegex(ValueError, "expected preview"):
                    prepare_module_prompt(module, request, provider, depth=2, resume=other, expected_preview=expected)
            self.assertFalse(provider.calls)
            packet = prepare_module_prompt(module, request, provider, depth=2, resume=failed[3],
                                           expected_preview=expected)
            self.assertEqual(provider.calls, ["D7", "D6b"])
            fresh = preview_module_prompt(module, request, depth=2)
            self.assertEqual(prepare_module_prompt(module, request, self.adapter, depth=2, resume=failed[-1],
                                                   expected_preview=fresh), packet)

    def test_suppressed_review_still_checks_the_trusted_request(self):
        for module, request in self.hosts:
            preview = preview_module_prompt(module, request, depth=0)
            self.assertIsNone(prepare_module_prompt(module, request, self.adapter, depth=0, expected_preview=preview))
            with self.assertRaisesRegex(ValueError, "expected preview"):
                prepare_module_prompt(module, request + "!", self.adapter, depth=0, expected_preview=preview)


class PlanningPreviewBindingTests(unittest.TestCase):
    def test_no_call_checkpoint_or_receipt_when_the_preview_changes(self):
        provider, writes = NarrowingProvider(), []
        options = dict(planning_stage="direction", expert_depth=2, supporting_domains=DOMAINS, max_calls=10)
        preview = preview_planning_prompt(MISSION, **options)
        earlier = deepcopy(preview)
        for change in (dict(supporting_domains=()), dict(expert_full=True), dict(expert_term_limit=1),
                       dict(expert_candidate_limit=4), dict(expert_diagnostic=True), dict(max_calls=11),
                       dict(context="private-context"), dict(expert_depth=0), dict(plan_scale="decision")):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "expected preview"):
                generate_planning_brief(MISSION, provider, **{**options, **change}, expected_preview=preview,
                                         review_checkpoint=writes.append, record=writes.append)
        for invalid in (False, {}, dict(preview, source_count=False), dict(preview, extra=True),
                        preview_planning_prompt(MISSION), dict(preview, calls={"private-token": True})):
            with self.assertRaisesRegex(ValueError, "expected preview") as exc:
                generate_planning_brief(MISSION, provider, **options, expected_preview=invalid)
            self.assertNotIn("private-token", str(exc.exception))
        self.assertEqual((provider.calls, provider.plans, writes), ([], [], []))
        self.assertEqual(earlier, preview)

    def test_policy_and_context_require_exact_independent_confirmation(self):
        source = produce("quant", "2", "sample")
        context = "private-token"
        binding = context_binding("quant", context, source)
        policy = SourcePolicy((("quant", "2"),), required_domains=("quant",))
        relaxed = SourcePolicy((("quant", "2"),))
        opts = dict(evidence=source, context=context, source_policy=policy, planning_stage="direction",
                    expected_context_binding=binding)
        preview = preview_planning_prompt(MISSION, **opts)
        provider, receipts = RecordingProvider([]), []
        cite_all(provider.payloads[-1], [source.checked_observation()])
        bad = (dict(source_policy=relaxed), dict(source_policy=None), dict(expected_context_binding=None))
        for change in bad:
            with self.assertRaisesRegex(ValueError, "expected preview"):
                generate_planning_brief(MISSION, provider, **{**opts, **change}, expected_preview=preview)
        self.assertEqual(provider.calls, 0)
        result = generate_planning_brief(MISSION, provider, **opts, expected_preview=preview, record=receipts.append)
        receipt, = receipts
        check = dict(mission_record=MISSION, parents=[source.receipt], source_policy=policy, context=context,
                     expected_preview=preview, expected_context_binding=binding)
        report = verify_planning_generation(result, receipt, fingerprint(receipt), **check)
        self.assertTrue(all(report[k] for k in ("source_policy_checked", "context_binding_checked",
                                                "preview_checked", "inputs_checked")))
        self.assertNotIn(context, str(report))
        for change in (*bad, dict(context=None), dict(mission_record=None)):
            with self.assertRaises(ValueError):
                verify_planning_generation(result, receipt, fingerprint(receipt), **{**check, **change})

    def test_all_stage_prefixes_and_usage_are_bound_to_the_planning_preview(self):
        opts = dict(planning_stage="direction", expert_depth=2, supporting_domains=DOMAINS,
                    expert_term_limit=1, expert_full=True, expert_diagnostic=True)
        saved = []
        generate_planning_brief(MISSION, NarrowingProvider(), review_checkpoint=saved.append, **opts)
        self.assertEqual(len(saved), 7)
        for n, resume in enumerate(saved, 1):
            provider, records = NarrowingProvider(), []
            options = dict(opts, resume_review=resume, provider=provider)
            preview = preview_planning_prompt(MISSION, **options)
            changed = deepcopy(resume)
            changed["usage"][0]["total_tokens"] += 1
            changed["checkpoint_id"] = fingerprint({k: v for k, v in changed.items() if k != "checkpoint_id"})
            with self.assertRaisesRegex(ValueError, "expected preview"):
                generate_planning_brief(MISSION, provider, resume_review=changed, expected_preview=preview, **opts)
            self.assertFalse(provider.calls or provider.plans)
            result = generate_planning_brief(MISSION, record=records.append, expected_preview=preview, **options)
            self.assertEqual(result["planning_preview_id"], fingerprint(preview))
            receipt, = records
            check = dict(mission_record=MISSION, include_review_summary=True, expected_preview=preview)
            report = verify_planning_generation(result, receipt, fingerprint(receipt), **check)
            self.assertTrue(report["preview_checked"])
            self.assertEqual(report["review_resume"]["reused_calls"], n)
            self.assertEqual(len(provider.calls) + len(provider.plans), 9 - n)
            self.assertNotIn("guidance", report)
            self.assertNotIn("checkpoint_id", str(report))
            other = preview_planning_prompt(MISSION, provider=provider, resume_review=changed, **opts)
            with self.assertRaisesRegex(ValueError, "expected preview"):
                verify_planning_generation(result, receipt, fingerprint(receipt), **dict(check, expected_preview=other))

    def test_legacy_and_unchecked_results_never_claim_preview_confirmation(self):
        preview = preview_planning_prompt(MISSION, planning_stage="direction")
        for expected in (None, preview):
            records = []
            result = generate_planning_brief(MISSION, RecordingProvider([]), record=records.append,
                                             planning_stage="direction", expected_preview=expected)
            receipt, = records
            args = result, receipt, fingerprint(receipt)
            self.assertNotIn("preview_checked", verify_planning_generation(*args, mission_record=MISSION))
            if expected is None:
                self.assertNotIn("planning_preview_id", result)
                with self.assertRaisesRegex(ValueError, "did not record"):
                    verify_planning_generation(*args, mission_record=MISSION, expected_preview=preview)
            else:
                with self.assertRaisesRegex(ValueError, "original mission"):
                    verify_planning_generation(*args, expected_preview=preview)
                self.assertTrue(verify_planning_generation(*args, mission_record=MISSION,
                                                           expected_preview=preview)["preview_checked"])

    def test_cloned_digest_cannot_hide_different_actual_techniques_or_ancestry(self):
        source = produce("quant", "2", "same observation")
        opts = dict(planning_stage="direction", evidence=source)
        other = produce("quant", "3", "same observation")
        provider, records = RecordingProvider([]), []
        cite_all(provider.payloads[-1], [source.checked_observation()])
        result = generate_planning_brief(MISSION, provider, record=records.append, **opts)
        for change in (dict(evidence=other), dict(supporting_domains=DOMAINS)):
            preview = preview_planning_prompt(MISSION, **{**opts, **change})
            self.assertEqual(preview["input_id"], records[0]["input_id"])
            wrong = dict(result, planning_preview_id=fingerprint(preview))
            receipt = dict(records[0], output_id=fingerprint(wrong))
            with self.assertRaisesRegex(ValueError, "expected preview"):
                verify_planning_generation(wrong, receipt, fingerprint(receipt), mission_record=MISSION,
                                           parents=[source.receipt], expected_preview=preview)


class PreviewHandoffTests(unittest.TestCase):
    def test_offline_cli_checks_joined_sources_without_the_provider_or_catalog(self):
        host = test_expert_cli.ExpertCliTests()
        host.setUp()
        self.addCleanup(host.doCleanups)
        pair = example_set()
        source, preview, receipt, context = (host.root / key for key in ("pair", "preview", "receipt", "context"))
        write_generation(source, pair.to_dict())
        context.write_text("private-token", encoding="utf-8")
        original = ("--mission", host.mission, "--context-file", context, "--evidence", source)
        policy = ("--evidence-from", "inventory", "1")
        options = ("--expert-catalog", host.table, "--expert-domain", "quant", "--max-calls", "2")
        report = cli(host.root, "prompt-preview", *original, *policy, *options, "--planning-stage", "direction")
        write_generation(preview, report)
        cite_all(host.responses[-1], pair.checked_observations())
        summary = host.cli(*original[2:], *policy, *options, "--expect-preview", preview)
        write_generation(receipt, summary)
        self.assertEqual(summary["planning_preview_id"], fingerprint(report))
        self.assertNotIn("private-token", json.dumps(summary))
        host.table.unlink()
        verify = ("planning-verify", "--generation", host.output, "--receipt", receipt, "--review-summary")
        guarded = ("--expect-preview", preview)
        before = {p: p.read_bytes() for p in host.root.iterdir()}
        checked = cli(host.root, *verify, *original, *policy, *guarded)
        for key in ("inputs_checked", "preview_checked", "source_policy_checked", "evidence_checked"):
            self.assertTrue(checked[key])
        self.assertNotIn("preview_checked", cli(host.root, *verify, *original))
        for inputs in (original, (*original, *policy, "--evidence-from", "inventory", "2"), (*original[:2], *policy)):
            cli(host.root, *verify, *inputs, *guarded, success=False)
        self.assertEqual(before, {p: p.read_bytes() for p in host.root.iterdir()})
        preview.write_text(json.dumps(dict(report, source_count=2.0)), encoding="utf-8")
        error = cli(host.root, *verify, *original, *policy, *guarded, success=False)
        self.assertIn("expected preview", error)
        self.assertEqual(len(host.calls), 2)
