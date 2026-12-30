"""Count attempts before invoking providers. Completed stages and receipts stay unchanged."""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import palamedes
from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, preview_planning_prompt
from palamedes_sdk.attempt_budget import (
    AttemptBudgetExceeded, create_attempt_budget, inspect_attempt_budget, open_attempt_budget,
)
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.expert_review import prepare_module_prompt, preview_module_prompt, verify_module_prompt
from palamedes_sdk.recording import RecordRejectedError
from palamedes_sdk.review_usage import prepare_metered_review, summarize_metered_review
from test_expert_review import StageProvider
from test_review_term_limit import NarrowingProvider, TIME


CAPTURE = "수집 원본 행 검증"
QUANT = "정정 전 수치"
MISSION = {"mission": "기획 인용 검증"}
PLAN = dict(planning_stage="direction", expert_depth=2, max_calls=6)
FIRST = ["D1", "D2", "D5", "D6"]
PAIR = ["draft", "revision"]


def _stage(name, minimum, domain="quant"):
    return dict(domain=domain, stage=name, minimum_calls=minimum)


class AttemptBudgetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "운영 예산.jsonl"

    def test_persistent_budget_and_counted_events(self):
        initial = create_attempt_budget(self.path, max_attempts=3)
        self.assertEqual(initial["remaining"], 3)
        if os.name != "nt":
            self.assertEqual(self.path.stat().st_mode & 0o077, 0)
        with open_attempt_budget(self.path) as reserve:
            reserve(_stage("D1", 3))
            reserve(_stage("D2", 2))
            with self.assertRaises(AttemptBudgetExceeded):
                reserve(_stage("D7", 2))
        with open_attempt_budget(self.path) as reserve:
            reserve(_stage("revision", 1, "planning"))
            with self.assertRaises(AttemptBudgetExceeded):
                reserve(_stage("D6b", 1))
        before = self.path.read_bytes()
        summary = inspect_attempt_budget(self.path)
        self.assertEqual(summary["attempts"], 3)
        self.assertEqual(summary["by_domain"], {"quant": 2, "planning": 1})
        self.assertEqual(summary["remaining"], 0)
        self.assertEqual(before, self.path.read_bytes())
        self.assertNotIn(str(self.path), json.dumps(summary))

    def test_no_implicit_creation_or_reset(self):
        with self.assertRaises(ValueError):
            inspect_attempt_budget(self.path)
        with self.assertRaises(ValueError), open_attempt_budget(self.path):
            self.fail("must not create the file")
        for bad in (True, None, "4", -1, 1.5):
            with self.assertRaises(ValueError):
                create_attempt_budget(self.path, max_attempts=bad)
        self.assertFalse(self.path.exists())
        create_attempt_budget(self.path, max_attempts=0)
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            create_attempt_budget(self.path, max_attempts=4)
        with open_attempt_budget(self.path) as reserve, self.assertRaises(AttemptBudgetExceeded):
            reserve(_stage("draft", 2, "planning"))
        self.assertEqual(before, self.path.read_bytes())

    def test_invalid_reservations_do_not_change_journal(self):
        create_attempt_budget(self.path, max_attempts=4)
        before = self.path.read_bytes()
        valid = _stage("D2", 2)
        with open_attempt_budget(self.path) as reserve:
            for bad in ({}, None, [], dict(valid, domain=" "), dict(valid, stage=""),
                        dict(valid, request="private"), dict(valid, minimum_calls=True),
                        dict(valid, minimum_calls=0), dict(valid, minimum_calls=0.1)):
                with self.assertRaises(ValueError):
                    reserve(bad)
        self.assertEqual(before, self.path.read_bytes())

    def test_malformed_incomplete_and_overspent_records(self):
        create_attempt_budget(self.path, max_attempts=2)
        with open_attempt_budget(self.path) as reserve:
            reserve(_stage("D1", 2))
            reserve(_stage("D2", 1))
        header, first, second = self.path.read_bytes().splitlines(keepends=True)
        for broken in (b"", b"{}\n", header[:-1], header + first[:-1], header + second,
                       header + first + first, header + first + second + second,
                       header + b"{bad input}\n", header + b"\xff\n"):
            self.path.write_bytes(broken)
            with self.assertRaises(ValueError):
                inspect_attempt_budget(self.path)
            with self.assertRaises(ValueError), open_attempt_budget(self.path):
                self.fail("invalid journal opened")
            self.assertEqual(self.path.read_bytes(), broken)

    def test_concurrent_writers_are_rejected(self):
        create_attempt_budget(self.path, max_attempts=2)
        with open_attempt_budget(self.path) as reserve:
            with self.assertRaisesRegex(ValueError, "in use"), open_attempt_budget(self.path):
                self.fail("second writer")
            reserve(_stage("D1", 2))
        self.assertEqual(inspect_attempt_budget(self.path)["remaining"], 1)

    def test_existing_files_and_symlinks_preserved(self):
        self.path.write_bytes(b'{"notes":"not a budget"}\n')
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            create_attempt_budget(self.path, max_attempts=4)
        with self.assertRaises(ValueError), open_attempt_budget(self.path):
            self.fail("opened unrelated file")
        self.assertEqual(before, self.path.read_bytes())
        if os.name != "nt":
            link = self.path.with_name("alias")
            link.symlink_to(self.path)
            with self.assertRaisesRegex(ValueError, "regular"), open_attempt_budget(link):
                self.fail("opened a symlink")
            self.assertEqual(before, link.read_bytes())

    def test_budget_does_not_wrap_host_exceptions(self):
        create_attempt_budget(self.path, max_attempts=4)
        with self.assertRaisesRegex(OSError, "host"), open_attempt_budget(self.path) as reserve:
            reserve(_stage("D1", 4))
            raise OSError("host")
        self.assertEqual(inspect_attempt_budget(self.path)["attempts"], 1)

    def test_reservations_survive_process_exit(self):
        create_attempt_budget(self.path, max_attempts=4)
        code = """import sys, os
from palamedes_sdk.attempt_budget import open_attempt_budget
with open_attempt_budget(sys.argv[1]) as reserve:
    reserve(dict(domain='quant', stage='D1', minimum_calls=4))
    os._exit(37)
"""
        proc = subprocess.run([sys.executable, "-B", "-c", code, str(self.path)],
                              cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=20)
        self.assertEqual(proc.returncode, 37, proc.stderr)
        with open_attempt_budget(self.path) as reserve, self.assertRaises(AttemptBudgetExceeded):
            reserve(_stage("D1", 4))
        self.assertEqual(inspect_attempt_budget(self.path)["remaining"], 3)


class AttemptIntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "budget.jsonl"

    def test_same_provider_budget_is_shared_across_three_domains(self):
        create_attempt_budget(self.path, max_attempts=14)
        for module, request in ((collection_module(None), CAPTURE), (quant_module(None), QUANT)):
            host = StageProvider()
            preview = preview_module_prompt(module, request, depth=2, max_calls=4)
            with open_attempt_budget(self.path) as reserve:
                result = prepare_metered_review(module, request, host, expected_preview=preview,
                                                 reserve_attempt=reserve)
            self.assertEqual(host.calls, FIRST)
            self.assertEqual(result.review.packet, prepare_module_prompt(module, request, StageProvider(), depth=2))
            summary = summarize_metered_review(module, result, expected_usage_id=fingerprint(result.usage))
            self.assertEqual(summary["new"]["calls"], 4)
        preview = preview_planning_prompt(MISSION, bind_inputs=True, **PLAN)
        with open_attempt_budget(self.path) as reserve:
            generated = generate_planning_brief(MISSION, NarrowingProvider(), expected_preview=preview,
                                                 reserve_attempt=reserve, **PLAN)
        self.assertEqual(generated["call_count"], 6)
        self.assertEqual(generated["planning_preview_id"], fingerprint(preview))
        summary = inspect_attempt_budget(self.path)
        self.assertEqual(summary["by_domain"], {"collection": 4, "quant": 4, "planning": 6})
        self.assertEqual(summary["remaining"], 0)
        events = [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines()[1:]]
        for row in events:
            self.assertEqual(set(row), {"attempt", "domain", "stage", "minimum_calls"})
        self.assertEqual([row["stage"] for row in events], FIRST * 3 + PAIR)
        self.assertEqual([row["minimum_calls"] for row in events], [4, 3, 2, 1] * 2 + [6, 5, 4, 3, 2, 1])

    def test_failed_review_and_checkpoint_keep_attempts(self):
        for failure in ("provider", "storage", "malformed"):
            with self.subTest(failure=failure):
                path = self.path.with_name(failure)
                create_attempt_budget(path, max_attempts=4)
                module, saved = quant_module(None), []
                provider = StageProvider(fail_at="D2" if failure == "provider" else None)

                def invoke(stage, inputs):
                    data = provider(stage, inputs)
                    return {} if stage == "D2" and failure == "malformed" else data

                def checkpoint(data):
                    if failure == "storage" and saved:
                        return False
                    saved.append(data)

                with open_attempt_budget(path) as reserve, self.assertRaises((RuntimeError, ValueError)):
                    prepare_module_prompt(module, QUANT, invoke, depth=2, checkpoint=checkpoint,
                                          reserve_attempt=reserve)
                self.assertEqual(provider.calls, ["D1", "D2"])
                self.assertEqual(len(saved), 1)
                second = StageProvider()
                with open_attempt_budget(path) as reserve, self.assertRaises(AttemptBudgetExceeded):
                    prepare_module_prompt(module, QUANT, second, depth=2, resume=saved[0], reserve_attempt=reserve)
                self.assertFalse(second.calls)
                self.assertEqual(inspect_attempt_budget(path)["attempts"], 2)

    def test_only_new_stages_reserve_attempts(self):
        module, saved = quant_module(None), []
        options = dict(depth=2, reserved_calls=2, max_calls=8)
        original = prepare_module_prompt(module, QUANT, StageProvider(repair=True), checkpoint=saved.append,
                                         **options)
        stages = FIRST + ["D7", "D6b"]
        for n, resume in enumerate(saved, 1):
            events = []
            preview = preview_module_prompt(module, QUANT, resume=resume, **options)
            packet = prepare_module_prompt(module, QUANT, StageProvider(repair=True), resume=resume,
                                           expected_preview=preview, reserve_attempt=events.append, **options)
            self.assertEqual(packet, original)
            self.assertEqual(events, [_stage(stage, (6 if i < 4 else 8) - i)
                                      for i, stage in enumerate(stages) if i >= n])
            verify_module_prompt(module, QUANT, packet, expected_preview=preview)

    def test_repair_pair_requires_room_with_held_calls(self):
        create_attempt_budget(self.path, max_attempts=7)
        provider = NarrowingProvider(repair=True)
        with open_attempt_budget(self.path) as reserve, self.assertRaises(AttemptBudgetExceeded):
            generate_planning_brief(MISSION, provider, reserve_attempt=reserve, **dict(PLAN, max_calls=8))
        self.assertEqual(provider.calls, FIRST)
        self.assertFalse(provider.plans)
        self.assertEqual(inspect_attempt_budget(self.path)["remaining"], 3)

    def test_narrowing_and_full_review_follow_preview(self):
        module, request = quant_module(None), "백테스트와 브라이어 점수"
        params = dict(depth=4, term_limit=1, full=True, diagnostic=True)
        preview = preview_module_prompt(module, request, **params)
        events = []
        result = prepare_metered_review(module, request, NarrowingProvider(choice={"terms": [TIME]}),
                                         expected_preview=preview, reserve_attempt=events.append)
        self.assertEqual([event["stage"] for event in events], preview["review_stages"])
        self.assertEqual([event["minimum_calls"] for event in events], list(range(9, 0, -1)))
        self.assertEqual(len(result.usage["calls"]), 9)
        self.assertEqual(events[2], _stage("D2b", 7))

    def test_callback_refusal_precedes_the_provider(self):
        async def deferred(event):
            return True

        for callback, error in ((deferred, TypeError), (False, TypeError), (Mock(return_value=1), RecordRejectedError),
                                (Mock(return_value=False), RecordRejectedError)):
            provider = NarrowingProvider()
            with self.assertRaises(error):
                prepare_module_prompt(collection_module(None), CAPTURE, provider, depth=2, reserve_attempt=callback)
            with self.assertRaises(error):
                generate_planning_brief(MISSION, provider, planning_stage="direction", reserve_attempt=callback)
            self.assertFalse(provider.plans)
            self.assertFalse(provider.calls)

    def test_replayed_or_invalid_previews_do_not_touch_budget(self):
        module = collection_module(None)
        saved = []
        args = dict(depth=2, max_calls=4)
        preview = preview_module_prompt(module, CAPTURE, **args)
        packet = prepare_module_prompt(module, CAPTURE, StageProvider(), checkpoint=saved.append, **args)
        blocked = Mock(side_effect=AssertionError("unexpected reservation or call"))
        with self.assertRaises(ValueError):
            prepare_module_prompt(module, CAPTURE + "!", blocked, expected_preview=preview,
                                  reserve_attempt=blocked, **args)
        self.assertEqual(packet, prepare_module_prompt(module, CAPTURE, blocked, resume=saved[-1],
                                                      reserve_attempt=blocked, **args))
        self.assertIsNone(prepare_module_prompt(module, CAPTURE, blocked, depth=0, reserve_attempt=blocked))
        blocked.assert_not_called()


    def test_failed_draft_and_revision_count_before_retry(self):
        for fail_at in ("draft", "revision"):
            class InterruptPlan(NarrowingProvider):
                def stream(self, messages):
                    data = json.loads(messages[-1]["content"])
                    if "stage" not in data and ("revision_instruction" in data) == (fail_at == "revision"):
                        raise RuntimeError("planning interrupted")
                    yield from super().stream(messages)

            path, saved = self.path.with_name(fail_at), []
            create_attempt_budget(path, max_attempts=7)
            with open_attempt_budget(path) as reserve, self.assertRaisesRegex(RuntimeError, "interrupted"):
                generate_planning_brief(MISSION, InterruptPlan(), review_checkpoint=saved.append,
                                        reserve_attempt=reserve, **PLAN)
            self.assertEqual(len(saved), 4)
            second = NarrowingProvider()
            with open_attempt_budget(path) as reserve:
                options = dict(PLAN, resume_review=saved[-1], reserve_attempt=reserve)
                if fail_at == "draft":
                    result = generate_planning_brief(MISSION, second, **options)
                    self.assertEqual(result["call_count"], 6)
                    self.assertEqual(result["review_resume"]["reused_calls"], 4)
                    self.assertEqual(len(second.plans), 2)
                else:
                    with self.assertRaises(AttemptBudgetExceeded):
                        generate_planning_brief(MISSION, second, **options)
                    self.assertFalse(second.plans)
            self.assertFalse(second.calls)
            self.assertEqual(inspect_attempt_budget(path)["attempts"], 7 if fail_at == "draft" else 6)

    def test_reservation_write_failure_aborts_before_provider(self):
        create_attempt_budget(self.path, max_attempts=6)
        provider = NarrowingProvider()
        with open_attempt_budget(self.path) as reserve:
            with patch("palamedes_sdk.attempt_budget.os.fsync", side_effect=OSError("full")):
                with self.assertRaisesRegex(ValueError, "save provider attempt"):
                    generate_planning_brief(MISSION, provider, reserve_attempt=reserve, **PLAN)
            with self.assertRaisesRegex(ValueError, "closed"):
                reserve(_stage("D1", 4))
        self.assertFalse(provider.calls)
        self.assertFalse(provider.plans)

    def test_corrupt_or_replaced_journal_blocks_before_call(self):
        if os.name == "nt":
            self.skipTest("Windows disallows renaming an open journal")
        create_attempt_budget(self.path, max_attempts=6)
        provider = NarrowingProvider()
        with open_attempt_budget(self.path) as reserve:
            self.path.rename(self.path.with_name("original"))
            create_attempt_budget(self.path, max_attempts=6)
            with self.assertRaisesRegex(ValueError, "changed"):
                generate_planning_brief(MISSION, provider, reserve_attempt=reserve, **PLAN)
        self.assertFalse(provider.calls)
        self.assertFalse(provider.plans)


class AttemptBudgetCliTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.budget = self.root / "shared journal.jsonl"
        self.report = self.root / "plan.json"
        mission = self.root / "mission.json"
        mission.write_text(json.dumps(MISSION), encoding="utf-8")
        self.plan = ["planning-brief", "--mission", str(mission), "--output", str(self.report),
                     "--expert-depth", "2", "--planning-stage", "direction", "--max-calls", "6",
                     "--attempt-budget", str(self.budget)]
        self.inspect = ["attempt-budget", "--file", str(self.budget)]

    def _cli(self, *args):
        options = palamedes.build_parser().parse_args(args)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            options.func(options)
        return json.loads(out.getvalue())

    def test_cli_limits_planning_after_resume(self):
        saved = self.root / "saved"
        created = self._cli(*self.inspect, "--create", "7")
        self.assertEqual(created["remaining"], 7)
        provider = NarrowingProvider(fail_at="D2")
        with patch("palamedes_planning_brief._planning_provider", return_value=provider):
            with self.assertRaises(RuntimeError):
                self._cli(*self.plan, "--review-checkpoints", str(saved))
        self.assertFalse(self.report.exists())
        self.assertEqual(self._cli(*self.inspect)["attempts"], 2)
        first, = saved.glob("*.json")
        again = NarrowingProvider()
        with patch("palamedes_planning_brief._planning_provider", return_value=again):
            result = self._cli(*self.plan, "--resume-review", str(first))
        self.assertEqual(result["call_count"], 6)
        self.assertEqual(again.calls, FIRST[1:])
        self.assertEqual(len(again.plans), 2)
        self.assertTrue(self.report.is_file())
        self.assertEqual(self._cli(*self.inspect)["remaining"], 0)
        self.assertNotIn(str(self.budget), self.report.read_text(encoding="utf-8"))

    def test_missing_budget_does_not_start_provider(self):
        with patch("palamedes_planning_brief._planning_provider") as provider:
            with self.assertRaisesRegex(ValueError, "open attempt budget"):
                self._cli(*self.plan)
            self.assertFalse(self.budget.exists())
            self.assertFalse(self.report.exists())
            provider.assert_not_called()
