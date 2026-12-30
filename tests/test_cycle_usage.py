"""Partial token reports are bounds, and interrupted attempts still use the budget."""

from copy import deepcopy
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import palamedes_chat as chat
import palamedes_observatory as observatory
from palamedes_cost_router import MODE_BUDGETS, enforced_budget
from palamedes_sdk import token_usage
from tests.test_palamedes_chat import (
    CognitionFixture, FakePalamedes, PalamedesIsolation, PartitionedProductProvider, StaticChatProvider,
    product_evidence_bundle,
)


def _cycle_options(root, product, reports, *, calls=10, ceiling=50, fail_at=None, invalid_first=False):
    provider_type = PartitionedProductProvider if product else StaticChatProvider

    class PartialProvider(provider_type):
        attempts = 0

        def stream(self, messages):
            index = self.attempts
            self.attempts += 1
            if self.attempts == fail_at:
                if reports[index] is not None:
                    self.last_usage = reports[index]
                raise RuntimeError("interrupted")
            if invalid_first and index == 0:
                self.calls.append(messages)
                payload = self._mission_payload()
                payload["evidence"][0]["confidence"] = "bad"
                yield json.dumps(payload)
            else:
                yield from super().stream(messages)
            self.last_usage = reports[index]

    store = chat.CognitionCycleStore(root / "cognition")
    options = dict(context="Choose one bounded mission.", cycle_store=store,
                   budget={"provider_calls_max": calls, "token_budget_high": ceiling})
    if product:
        options.update(provider=PartialProvider(CognitionFixture()), evidence_bundle=product_evidence_bundle(root))
        return chat.run_partitioned_product_cycle, options
    options.update(provider=PartialProvider(), palamedes_module=FakePalamedes(root))
    return chat.run_cognition_cycle, options


class CycleUsageTests(unittest.TestCase):
    def test_accounting_distinguishes_subtotals_from_complete_usage(self):
        rows = [
            ([], 0, 0, 0),
            ([{}, {"total_tokens": True}, {"cached_input_tokens": 9}], None, None, 3),
            ([{"input_tokens": 0}], 0, None, 1),
            ([{"completion_tokens": 3}, {"prompt_tokens": 8}], 11, None, 2),
            ([{"total_tokens": 8, "input_tokens": 6}, {"output_tokens": 4}], 12, None, 1),
            ([{"input_tokens": 8, "output_tokens": 3, "cached_input_tokens": 5}], 11, 11, 0),
            ([{"input_tokens": 3, "output_tokens": 6, "total_tokens": 15}], 15, 15, 0),
            ([{"total_tokens": 0}, {}], 0, None, 1),
        ]
        for reports, known, total, partial in rows:
            with self.subTest(reports=reports):
                self.assertEqual(token_usage.summarize_token_usage(iter(reports)),
                                 dict(known_tokens=known, total_tokens=total, incomplete_token_calls=partial))

    def test_threshold_from_partial_reports_refuses_both_paths(self):
        for product in (False, True):
            for counts, known, status in [
                ({"prompt_tokens": 80}, 80, "overrun"),
                ({"output_tokens": 50}, 50, "incomplete"),
                ({"input_tokens": 40, "total_tokens": 50}, 50, "within_preflight_ceiling"),
            ]:
                with self.subTest(product=product, counts=counts), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    run, options = _cycle_options(root, product, [counts] * 10)
                    with self.assertRaisesRegex(ValueError, "token budget exhausted"):
                        run(**options)
                    self.assertEqual(options["provider"].attempts, 1)
                    cycle = json.loads(next((root / "cognition").glob("cycle-*.json")).read_text())
                    self.assertEqual(chat._cycle_budget_spent(cycle), (1, known))
                    state = cycle["budget_accounting"]
                    self.assertEqual(state["status"], status)
                    self.assertEqual(state["known_tokens"], known)
                    self.assertEqual(state["tokens_spent"], counts.get("total_tokens"))
                    self.assertEqual(state["incomplete_token_calls"], int("total_tokens" not in counts))
                    self.assertEqual(cycle["provider_usage"]["token_accounting"]["known_tokens"], known)
                    self.assertEqual(bool(state["overrun_message"]), known > 50)

    def test_reported_failure_consumes_attempt_before_resume(self):
        for product in (False, True):
            for report, known in [(None, 5), ({"input_tokens": 72, "ignored": "private-field"}, 77),
                                  ({"total_tokens": 5}, 10)]:
                with self.subTest(product=product, report=report), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    run, options = _cycle_options(root, product, [{"total_tokens": 5}, report, {}],
                                                  fail_at=2, calls=2, ceiling=500)
                    with self.assertRaisesRegex(RuntimeError, "interrupted"):
                        run(**options)
                    saved = next((root / "cognition").glob("cycle-*.json"))
                    first = json.loads(saved.read_text())
                    self.assertNotIn("private-field", saved.read_text())
                    self.assertEqual(chat._cycle_budget_spent(first), (2, known))
                    self.assertEqual(first["provider_usage"]["attempted_calls"], 2)
                    self.assertTrue(first["rejected_artifacts"][0]["attempted"])
                    self.assertEqual(first["budget_accounting"]["known_tokens"], known)
                    with self.assertRaisesRegex(ValueError, "provider-call budget exhausted"):
                        run(**options, resume_cycle_id=first["cognition_cycle_id"])
                    self.assertEqual(options["provider"].attempts, 2)
                    self.assertEqual(chat._cycle_budget_spent(json.loads(saved.read_text())), (2, known))

    def test_known_spending_includes_rejected_and_reused_calls(self):
        artifacts = [dict(role="first", provider_usage={"prompt_tokens": 10}),
                     dict(role="reused", checkpoint_reused=True, provider_usage={"total_tokens": 7}),
                     dict(role="rejected", provider_usage={"completion_tokens": 3})]
        old = deepcopy(artifacts)
        cycle = dict(precycle_artifacts=artifacts[:1], artifacts=artifacts[1:2], rejected_artifacts=artifacts[2:])
        summary = chat._cognition_usage_summary(StaticChatProvider(), artifacts)
        self.assertEqual(summary["totals"], dict(input_tokens=10, total_tokens=7, output_tokens=3))
        self.assertEqual(summary["token_accounting"], dict(
            known_tokens=20, total_tokens=None, incomplete_token_calls=2))
        self.assertEqual(chat._cycle_budget_spent(cycle), (3, 20))
        self.assertEqual(artifacts, old)

    def test_resuming_with_no_budget_keeps_original_limits(self):
        for product in (False, True):
            for explicit in (False, True):
                with self.subTest(product=product, explicit=explicit), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    run, options = _cycle_options(root, product, [{"prompt_tokens": 50}] * 10)
                    with self.assertRaisesRegex(ValueError, "token budget exhausted"):
                        run(**options)
                    path = next((root / "cognition").glob("cycle-*.json"))
                    budget = options.pop("budget")
                    if explicit:
                        options["resume_cycle_id"] = json.loads(path.read_text())["cognition_cycle_id"]
                    with self.assertRaisesRegex(ValueError, "token budget exhausted"):
                        run(**options)
                    self.assertEqual(json.loads(path.read_text())["budget"], budget)
                    self.assertEqual(options["provider"].attempts, 1)

    def test_invalid_or_changed_budget_stops_before_side_effects(self):
        for product in (False, True):
            with self.subTest(product=product), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                run, options = _cycle_options(root, product, [{"total_tokens": 50}] * 10, calls=1)
                for invalid in (True, 1.0, -1, "1", None):
                    options["budget"]["provider_calls_max"] = invalid
                    with self.assertRaisesRegex(ValueError, "budget"):
                        run(**options)
                self.assertEqual(options["provider"].attempts, 0)
                self.assertFalse(list((root / "cognition").glob("cycle-*.json")))
                options["budget"]["provider_calls_max"] = 1
                with self.assertRaisesRegex(ValueError, "budget exhausted"):
                    run(**options)
                path = next((root / "cognition").glob("cycle-*.json"))
                saved = path.read_bytes()
                for different in (dict(provider_calls_max=2, token_budget_high=100), {}):
                    options["budget"] = different
                    with self.assertRaisesRegex(ValueError, "exactly match"):
                        run(**options)
                    self.assertEqual(path.read_bytes(), saved)
                self.assertEqual(options["provider"].attempts, 1)

    def test_legacy_unbudgeted_cycle_accepts_first_explicit_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run, options = _cycle_options(root, False, [{"total_tokens": 3}, None, {}], fail_at=2)
            options.pop("budget")
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                run(**options)
            path = next((root / "cognition").glob("cycle-*.json"))
            existing = json.loads(path.read_text())
            existing.pop("budget", None)
            path.write_text(json.dumps(existing))
            run_args = dict(options, resume_cycle_id=existing["cognition_cycle_id"], budget={"provider_calls_max": 2})
            with self.assertRaisesRegex(ValueError, "provider-call budget exhausted"):
                run(**run_args)
            self.assertEqual(options["provider"].attempts, 2)
            self.assertEqual(json.loads(path.read_text())["budget"], {"provider_calls_max": 2})

    def test_legacy_usage_displays_bounds_without_editing_cycle(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / ".palamedes"
            record = state / "missions/cognition/cycle-000000000001.json"
            record.parent.mkdir(parents=True)
            for usage, total, minimum, label in [
                (dict(attempted_calls=1, totals={"total_tokens": 0}), 0, 0, "0"),
                (dict(attempted_calls=1, totals={"input_tokens": 80}), None, 80, "≥80"),
                (dict(attempted_calls=2, totals={"total_tokens": 10}, unmetered_calls=1), None, 10, "≥10"),
                (dict(attempted_calls=2, totals={"input_tokens": 10, "output_tokens": 4,
                                                 "total_tokens": False}), None, 14, "≥14"),
                (dict(attempted_calls=1, totals={}), None, None, "—"),
                (dict(attempted_calls=2, roles=[dict(usage={"total_tokens": 4}), dict(usage={"output_tokens": 3})],
                      totals={"total_tokens": 4, "output_tokens": 3}), None, 7, "≥7"),
            ]:
                with self.subTest(usage=usage):
                    record.write_text(json.dumps(dict(provider_usage=usage, cognition_cycle_id=record.stem)))
                    saved = record.read_bytes()
                    snapshot = observatory.build_observatory(state)
                    latest = snapshot["operations_board"]["latest_cycle"]
                    self.assertEqual(latest["tokens"], total)
                    self.assertEqual(latest["known_tokens"], minimum)
                    self.assertIn("tokens=" + label, observatory.render_cli(snapshot))
                    self.assertEqual(saved, record.read_bytes())

    def test_cli_micro_passes_the_declared_ceiling(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"PALAMEDES_REF_ROOT": ""}):
            root = Path(directory)
            ceiling = enforced_budget(MODE_BUDGETS["micro"])
            amount = ceiling["token_budget_high"] + 1
            _, options = _cycle_options(root, False, [{"prompt_tokens": amount}, {}], invalid_first=True)
            provider = options["provider"]
            output = io.StringIO()
            with PalamedesIsolation(root) as isolated:
                chat.run_chat(
                    palamedes_module=isolated, provider=provider, session_id="micro-budget",
                    input_stream=io.StringIO("/cycle --mode micro Fix one bounded parser rule\n/quit\n"),
                    output=output,
                )
                saved = json.loads(next(root.rglob("cycle-*.json")).read_text())
            self.assertEqual(provider.attempts, 1)
            self.assertEqual(saved["status"], "failed")
            self.assertEqual(saved["budget"], ceiling)
            self.assertEqual(saved["budget_accounting"]["known_tokens"], amount)
            self.assertIn("token budget exhausted", output.getvalue())
            self.assertIn(f"tokens=≥{amount}", output.getvalue())

    def test_micro_repair_consumes_the_same_budget(self):
        for calls in (1, 2):
            with self.subTest(calls=calls), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                _, options = _cycle_options(root, False, [{"input_tokens": 10}, {"total_tokens": 4}],
                                            calls=calls, invalid_first=True)
                if calls == 1:
                    with self.assertRaisesRegex(ValueError, "provider-call budget exhausted"):
                        chat.run_micro_cycle(**options)
                else:
                    result = chat.run_micro_cycle(**options)
                    self.assertEqual(result["cycle"]["status"], "selected")
                    self.assertEqual(result["cycle"]["budget_accounting"]["known_tokens"], 14)
                options.pop("budget")
                if calls == 1:
                    with self.assertRaisesRegex(ValueError, "provider-call budget exhausted"):
                        chat.run_micro_cycle(**options)
                else:
                    replay = chat.run_micro_cycle(**options)
                    self.assertEqual(replay["cycle"]["live_model_call_count"], 0)
                    self.assertEqual(replay["cycle"]["budget_accounting"]["known_tokens"], 14)
                self.assertEqual(options["provider"].attempts, calls)

    def test_micro_failure_keeps_usage_on_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            _, options = _cycle_options(Path(directory), False, [{"completion_tokens": 7}, {"input_tokens": 2}],
                                        fail_at=1)
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                chat.run_micro_cycle(**options)
            result = chat.run_micro_cycle(**options)
            self.assertEqual(result["cycle"]["provider_usage"]["attempted_calls"], 2)
            self.assertEqual(result["cycle"]["budget_accounting"]["known_tokens"], 9)
            self.assertIsNone(result["cycle"]["budget_accounting"]["tokens_spent"])
