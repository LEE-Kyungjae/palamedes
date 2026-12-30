"""Verify a host's chosen version before a fresh review and again on receipt."""

from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from palamedes_observe import fingerprint
from palamedes_sdk.dataground_artifacts import StoredArtifactCheck
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.expert_prompt import PromptProfile, Technique
from palamedes_sdk.expert_review import prepare_module_prompt, preview_module_prompt, verify_module_prompt
from palamedes_sdk.modules import Module, run_module
from palamedes_sdk.review_usage import prepare_metered_review, summarize_metered_review
from test_expert_review import StageProvider
from test_quant_handoff import cli


class ModuleVersionPreviewTests(unittest.TestCase):
    def test_cli_binds_the_selected_version_without_opening_evidence(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for module, request in [(quant_module(Mock()), "백테스트 private-token"),
                                    (collection_module(Mock()), "원본 수집 private-token")]:
                (root / "request").write_text(request, encoding="utf-8")
                options = ["prompt-preview", "--module", module.domain, "--request-file", "request",
                           "--expert-depth", "2", "--module-version"]
                actual = cli(root, *options, module.version)
                self.assertEqual(actual, preview_module_prompt(module, request, depth=2, module_version=module.version))
                self.assertEqual(actual["module_version"], module.version)
                self.assertFalse(actual["execution_authority_issued"])
                self.assertEqual(actual["calls"]["minimum"], 4)
            cli(root, *options, " ", success=False)
            (root / "mission").write_text('{"mission":"test"}', encoding="utf-8")
            cli(root, "prompt-preview", "--mission", "mission", "--module-version", "2", success=False)

    def test_preview_defers_to_an_installed_module_and_rejects_invalid_versions(self):
        module = quant_module(Mock())
        profile = PromptProfile(module.domain, module.techniques)
        request = "Review the backtest"
        for target in (module, profile):
            for bad in ("", " ", " 2", "2 ", 2, False, [], {}):
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "version"):
                    preview_module_prompt(target, request, depth=3, module_version=bad)
        with self.assertRaisesRegex(ValueError, "version"):
            preview_module_prompt(module, request, depth=3, module_version="02")
        self.assertEqual(preview_module_prompt(profile, request, depth=3, module_version="02")["module_version"], "02")

    def test_switching_between_quant_readers_stops_before_attempts_or_checkpoints(self):
        blocked = Mock(side_effect=AssertionError("Unexpected host callback"))
        rows = quant_module(blocked)
        files = quant_module(blocked, stored_artifact=StoredArtifactCheck(blocked))
        request = "백테스트를 점검해"
        for source, target in ((rows, files), (files, rows)):
            preview = preview_module_prompt(source, request, depth=2, module_version=source.version)
            self.assertEqual(preview["guidance"], preview_module_prompt(target, request, depth=2)["guidance"])
            with self.assertRaisesRegex(ValueError, "expected preview"):
                prepare_metered_review(target, request, blocked, expected_preview=preview,
                                       checkpoint=blocked, reserve_attempt=blocked)
            other = prepare_module_prompt(target, request, StageProvider(), depth=2)
            with self.assertRaisesRegex(ValueError, "expected preview"):
                verify_module_prompt(target, request, other, expected_preview=preview)
        blocked.assert_not_called()

    def test_custom_version_survives_metering_execution_and_replay(self):
        method = Technique("audit", "Traceability", "audit", "List changes", "Check a record", "audit policy")
        module = Module("audit", "2026.12-rc1", (method,), Mock(return_value={"ok": True}),
                        Mock(return_value=("report",)))
        request = "audit"
        preview = preview_module_prompt(module, request, depth=3, max_calls=7, module_version=module.version)
        metered = prepare_metered_review(module, request, StageProvider(repair=True),
                                          expected_preview=json.loads(json.dumps(preview)))
        outcome = run_module(module, request, {}, prepared_prompt=metered.review.packet,
                             expected_preview=preview, record=[].append)
        self.assertEqual(outcome.receipt["module_preview_id"], fingerprint(preview))
        self.assertEqual(outcome.receipt["version"], module.version)
        summary = summarize_metered_review(module, metered, expected_usage_id=fingerprint(metered.usage),
                                           outcome=outcome)
        self.assertEqual(summary["module_version"], module.version)
        self.assertTrue(summary["outcome_checked"] and summary["usage_id_checked"] and summary["preview_checked"])
        self.assertEqual(len(summary["calls"]), 7)
        self.assertNotIn("module_version", module.execute.call_args.args[1])

    def test_existing_previews_and_checkpoints_keep_their_identity(self):
        module = collection_module(Mock())
        request = "원본 수집"
        saved = []
        fresh = preview_module_prompt(module, request, depth=2)
        self.assertNotIn("module_version", fresh)
        pinned = preview_module_prompt(module, request, depth=2, module_version=module.version)
        self.assertEqual(pinned, dict(fresh, module_version=module.version))
        packet = prepare_module_prompt(module, request, StageProvider(), depth=2, checkpoint=saved.append,
                                       expected_preview=fresh)
        for state in saved:
            resumed = preview_module_prompt(module, request, depth=2, resume=state)
            self.assertEqual(resumed, preview_module_prompt(module, request, depth=2, resume=state,
                                                            module_version=module.version))
            self.assertNotIn("module_version", resumed)
            verify_module_prompt(module, request, packet, expected_preview=resumed)
            with self.assertRaises(ValueError):
                preview_module_prompt(replace(module, version="2"), request, depth=2, resume=state)
            self.assertEqual(prepare_module_prompt(module, request, StageProvider(), depth=2, resume=state,
                                                   expected_preview=pinned), packet)

    def test_versioned_preview_cannot_replace_the_recorded_approval(self):
        module = Module("audit", "A", (Technique("audit", "Audit", "audit", "Check", "Replay", "policy"),),
                        Mock(return_value={"ok": True}), Mock(return_value=("report",)))
        request = "audit"
        fresh = preview_module_prompt(module, request, depth=2)
        pinned = dict(fresh, module_version=module.version)
        packet = prepare_module_prompt(module, request, StageProvider(), depth=2, expected_preview=pinned)
        for original, swapped in ((fresh, pinned), (pinned, fresh)):
            result = run_module(module, request, {}, prepared_prompt=packet,
                                expected_preview=original, record=[].append)
            with self.assertRaisesRegex(ValueError, "preview"):
                verify_module_prompt(module, request, packet, outcome=result, expected_preview=swapped)
        for version in (None, 1, ["A"], "B"):
            with self.assertRaisesRegex(ValueError, "expected preview"):
                prepare_module_prompt(module, request, Mock(), depth=2,
                                      expected_preview=dict(fresh, module_version=version))

    def test_unreviewed_requests_do_not_gain_extra_calls(self):
        module = collection_module(Mock())
        for depth, request in ((0, "원본 수집"), (2, "일반 확인")):
            preview = preview_module_prompt(module, request, depth=depth, module_version=module.version)
            self.assertEqual(preview["calls"]["minimum"], 0)
            provider = Mock()
            self.assertIsNone(prepare_module_prompt(module, request, provider, depth=depth, expected_preview=preview))
            provider.assert_not_called()
