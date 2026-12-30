"""Provider metadata stays in the host. Only token counts belong in saved usage."""

from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

import palamedes
import palamedes_chat as chat
import palamedes_proof as proof
from palamedes_observe import fingerprint
from palamedes_planning_brief import (
    generate_planning_brief, preview_planning_prompt, verify_planning_generation,
)
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.expert_review import preview_module_prompt
from palamedes_sdk.review_usage import prepare_metered_review, ReviewResponse, summarize_metered_review
from palamedes_sdk.token_usage import normalize_token_usage
import palamedes_watch as watch
from test_palamedes_watch import FakePalamedes, snapshot, StaticWakeProvider
from test_review_term_limit import NarrowingProvider


MISSION = {"mission": "기획 인용 검증"}
PLAN = dict(planning_stage="direction", expert_depth=2, max_calls=8)
MARKER = "private-provider-note"
RAW = {"prompt_tokens": 4, "completion_tokens": 3, "cached_input_tokens": 1,
       "trace": {"message": MARKER}, "internal_id": 81}
COUNTS = dict(input_tokens=4, output_tokens=3, cached_input_tokens=1, total_tokens=7)


def _provider(usage):
    provider = NarrowingProvider(repair=True)
    provider.last_usage = usage
    return provider


class PlanningUsageTests(unittest.TestCase):
    def test_new_reviews_and_plans_only_save_counts(self):
        source = deepcopy(RAW)
        records, stages, attempts = [], [], []
        result = generate_planning_brief(
            MISSION, _provider(source), review_checkpoint=stages.append, record=records.append,
            reserve_attempt=attempts.append, **PLAN,
        )
        self.assertEqual(source, RAW)
        self.assertEqual(len(stages), 6)
        for n, checkpoint in enumerate(stages, 1):
            self.assertEqual(checkpoint["usage"], [COUNTS] * n)
        self.assertEqual(result["provider_usage"], [COUNTS] * 8)
        receipt, = records
        report = verify_planning_generation(result, receipt, fingerprint(receipt), mission_record=MISSION,
                                            include_review_summary=True)
        self.assertEqual(report["review_summary"]["new"]["total_tokens"], 56)
        self.assertNotIn(MARKER, json.dumps([result, records, attempts, stages, report]))

    def test_provider_metadata_cannot_break_publication(self):
        for report, expected in (
            ({"trace": object(), "total_tokens": 4}, {"total_tokens": 4}),
            (dict(input_tokens=1, debug=b"opaque"), {"input_tokens": 1}),
            (dict(output_tokens=3, marker=float("nan")), {"output_tokens": 3}),
            ({"input_tokens": True, "output_tokens": -1}, {}),
            (MappingProxyType(RAW), COUNTS), (["bad"], {}), ("opaque", {}), (42, {}), (None, {}),
        ):
            with self.subTest(usage=report):
                stages, records = [], []
                result = generate_planning_brief(MISSION, _provider(report), review_checkpoint=stages.append,
                                                 record=records.append, **PLAN)
                self.assertEqual(result["provider_usage"], [expected] * 8)
                self.assertEqual(stages[-1]["usage"], [expected] * 6)
                json.dumps([stages, records, result], allow_nan=False)

    def test_legacy_checkpoints_are_filtered_after_verification(self):
        saved = []
        generate_planning_brief(MISSION, _provider(COUNTS), review_checkpoint=saved.append, **PLAN)
        old = saved[3]
        old["usage"] = [deepcopy(RAW) for _ in old["usage"]]
        old["checkpoint_id"] = fingerprint({k: v for k, v in old.items() if k != "checkpoint_id"})
        before = deepcopy(old)
        next_provider = _provider({"total_tokens": 9})
        opts = dict(PLAN, resume_review=old, provider=next_provider)
        preview = preview_planning_prompt(MISSION, **opts)
        self.assertEqual(preview["review_resume"]["checkpoint_id"], old["checkpoint_id"])
        stages, receipts = [], []
        result = generate_planning_brief(MISSION, **opts, expected_preview=preview,
                                         review_checkpoint=stages.append, record=receipts.append)
        self.assertEqual(old, before)
        self.assertEqual(next_provider.calls, ["D7", "D6b"])
        self.assertEqual(result["provider_usage"], [COUNTS] * 4 + [{"total_tokens": 9}] * 4)
        receipt, = receipts
        report = verify_planning_generation(result, receipt, fingerprint(receipt), mission_record=MISSION,
                                            include_review_summary=True, expected_preview=preview)
        self.assertEqual(report["review_summary"]["reused"]["total_tokens"], 28)
        self.assertEqual(report["review_summary"]["new"]["total_tokens"], 36)
        self.assertNotIn(MARKER, json.dumps([stages, receipt, preview, result, report]))
        # Filtering first would let different metadata reuse a pinned checkpoint.
        altered = deepcopy(old)
        altered["usage"][0]["trace"]["message"] = "other"
        provider = _provider(COUNTS)
        calls = []
        for signed in (False, True):
            if signed:
                altered["checkpoint_id"] = fingerprint({k: v for k, v in altered.items() if k != "checkpoint_id"})
            with self.assertRaises(ValueError):
                generate_planning_brief(MISSION, provider, resume_review=altered, expected_preview=preview,
                                         reserve_attempt=calls.append, **PLAN)
            self.assertFalse(calls or provider.calls or provider.plans)

    def test_cli_checkpoints_and_generation_are_filtered(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            mission = root / "mission.json"
            mission.write_text(json.dumps(MISSION), encoding="utf-8")
            before = mission.read_bytes()
            saved = root / "stages"
            output = root / "plan.json"
            args = palamedes.build_parser().parse_args([
                "planning-brief", "--mission", str(mission), "--output", str(output),
                "--planning-stage", "direction", "--expert-depth", "2", "--review-checkpoints", str(saved),
            ])
            out = io.StringIO()
            with patch("palamedes_planning_brief._planning_provider", return_value=_provider(RAW)), redirect_stdout(out):
                args.func(args)
            self.assertEqual(len(list(saved.glob("*.json"))), 6)
            self.assertEqual(json.loads(out.getvalue())["call_count"], 8)
            self.assertNotIn(MARKER, out.getvalue())
            self.assertEqual(mission.read_bytes(), before)
            for path in root.rglob("*.json"):
                self.assertNotIn(MARKER.encode(), path.read_bytes())


class HostUsageTests(unittest.TestCase):
    def test_usage_is_private_across_module_hosts(self):
        for module, request in ((collection_module(None), "원본 행 검증"), (quant_module(None), "정정 전 수치")):
            reports = iter([MappingProxyType(RAW), {"total_tokens": 0}, {MARKER: 4}, "unknown"])
            provider = NarrowingProvider()
            preview = preview_module_prompt(module, request, depth=2)
            stages = []
            result = prepare_metered_review(
                module, request, lambda stage, inputs: ReviewResponse(provider(stage, inputs), next(reports)),
                expected_preview=preview, checkpoint=stages.append,
            )
            summary = summarize_metered_review(module, result, expected_usage_id=fingerprint(result.usage))
            self.assertEqual([r["total_tokens"] for r in summary["calls"]], [7, 0, None, None])
            self.assertEqual(summary["new"]["known_tokens"], 7)
            self.assertEqual(summary["new"]["unreported_calls"], 2)
            self.assertIsNone(summary["new"]["total_tokens"])
            self.assertNotIn(MARKER, json.dumps([result.usage, stages, summary]))

    def test_zero_and_missing_usage_stay_distinct(self):
        for source, counts in ((None, {}), ("opaque", {}), ({MARKER: 71}, {}),
                               ({"input_tokens": -1, "output_tokens": True}, {}),
                               ({"total_tokens": 0}, {"total_tokens": 0}), (MappingProxyType(RAW), COUNTS)):
            with self.subTest(usage=source):
                provider = _provider(source)
                custody = "provider_reported" if counts else "unmetered"
                measured = chat._capture_provider_usage(provider, "editor")
                artifact = chat._role_artifact(role="editor", call_index=1, prompt="verify",
                                               output={"ok": True}, provider=provider)
                self.assertEqual(measured["custody"], custody)
                self.assertEqual(measured["usage"], counts)
                self.assertEqual(artifact["usage_custody"], custody)
                self.assertEqual(artifact.get("provider_usage", {}), counts)
                summary = chat._cognition_usage_summary(provider, [artifact])
                self.assertEqual(summary["totals"], counts)
                self.assertEqual(summary["metered_calls"], int(bool(counts)))
                self.assertEqual(summary["unmetered_calls"], int(not counts))

    def test_codex_event_is_normalized_at_capture(self):
        response = [
            {"type": "item.completed", "item": {"type": "agent_message", "text": "done"}},
            {"type": "turn.completed", "usage": dict(RAW, extra=9, total_tokens=True)},
        ]
        fixture = SimpleNamespace(returncode=0, stdout="\n".join(map(json.dumps, response)), stderr="")
        provider = chat.CodexCliChatProvider(model="fixture")
        with patch("palamedes_chat.shutil.which", return_value="/bin/codex"), patch(
            "palamedes_chat.subprocess.run", return_value=fixture
        ):
            self.assertEqual("".join(provider.stream([{"role": "user", "content": "sample"}])), "done")
        self.assertEqual(provider.last_usage, COUNTS)

    def test_proof_keeps_reasoning_without_double_counting(self):
        for reasoning in (2, 0, -1, True, "1", None):
            with self.subTest(reasoning=reasoning):
                events = [
                    {"type": "item.completed", "item": {"type": "agent_message", "text": '{"ok": true}'}},
                    {"type": "turn.completed", "usage": dict(RAW, reasoning_output_tokens=reasoning)},
                ]
                fixture = SimpleNamespace(returncode=0, stdout="\n".join(map(json.dumps, events)), stderr="")
                engine = proof.MeteredCodex(model="fixture")
                with patch("palamedes_chat.shutil.which", return_value="/bin/codex"), patch(
                    "palamedes_chat.subprocess.run", return_value=fixture
                ):
                    self.assertEqual(engine.call(system="test", prompt="check"), {"ok": True})
                expected = dict(COUNTS)
                if type(reasoning) is int and reasoning >= 0:
                    expected["reasoning_output_tokens"] = reasoning
                tokens = engine.usage()["token_usage"]
                self.assertEqual(tokens, expected)
                self.assertEqual(normalize_token_usage(tokens), COUNTS)

    def test_precycle_discards_metadata_without_changing_call_count(self):
        provider = _provider(None)
        rows = [
            dict(role="first", custody="provider_reported", usage={MARKER: 8}),
            dict(role="second", custody="provider_reported", usage=deepcopy(RAW)),
        ]
        report = dict(provider=provider.provider_name, model=provider.model, roles=rows, attempted_calls=2)
        saved = deepcopy(report)
        artifacts = chat._precycle_usage_artifacts(report, provider=provider)
        self.assertEqual(report, saved)
        self.assertNotIn(MARKER, json.dumps(artifacts))
        self.assertEqual(artifacts[0]["usage_custody"], "unmetered")
        self.assertNotIn("provider_usage", artifacts[0])
        self.assertEqual(artifacts[1]["provider_usage"], COUNTS)
        self.assertEqual(chat._cycle_budget_spent(dict(precycle_artifacts=artifacts)), (2, 7))

    def test_legacy_usage_is_clean_in_summary_without_editing_inputs(self):
        original = [
            dict(role="editor", usage_custody="provider_reported", provider_usage=deepcopy(RAW)),
            dict(role="review", usage_custody="provider_reported", provider_usage={MARKER: 17}),
            dict(role="writer", usage_custody="provider_reported", provider_usage={"total_tokens": 0}),
        ]
        saved = deepcopy(original)
        summary = chat._cognition_usage_summary(_provider(None), original)
        self.assertEqual(summary["totals"], COUNTS)
        self.assertEqual(summary["metered_calls"], 2)
        self.assertEqual(summary["unmetered_calls"], 1)
        self.assertNotIn(MARKER, json.dumps(summary))
        self.assertEqual(original, saved)

    def test_cycle_budget_uses_the_same_normalization(self):
        values = [RAW, {"input_tokens": 3, "output_tokens": 6, "total_tokens": 15},
                  {"total_tokens": -6}, {"total_tokens": True}, {"cached_input_tokens": 1}]
        artifacts = [dict(role="editor", usage_custody="provider_reported", provider_usage=row) for row in values]
        cycle = dict(precycle_artifacts=artifacts[:1], artifacts=artifacts[1:3], rejected_artifacts=artifacts[3:])
        self.assertEqual(chat._cycle_budget_spent(cycle), (5, 22))
        self.assertEqual(chat._cognition_usage_summary(_provider(None), artifacts)["totals"]["total_tokens"], 22)
        self.assertEqual(normalize_token_usage({"total_tokens": 15}), {"total_tokens": 15})


class WatchUsageTests(unittest.TestCase):
    def _watch(self, first, second):
        reports = iter((first, second))

        class MeteredProvider(StaticWakeProvider):
            def stream(self, messages):
                yield from super().stream(messages)
                self.last_usage = next(reports)

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = watch.WatchStore(root / "watch")
            current = snapshot("document_set_or_content_changed")
            with patch("palamedes_watch.collect_observation", return_value=current):
                wake = watch.watch_once(
                    workspace=root, store=store, palamedes_module=FakePalamedes(root),
                    ref_root=None, test_command="", test_timeout=10, provider=MeteredProvider(),
                    auto_cognition=True, wake_initial=False, max_calls_per_wake=2,
                    max_calls_per_day=10, max_calls_total=20,
                )
            self.assertEqual(wake["execution"]["model_call_count"], 2)
            self.assertEqual(wake["execution"]["status"], "completed")
            state = store.load_state()
            self.assertEqual(state["total_tokens"], state["daily_tokens"])
            for path in (root / "watch").rglob("*"):
                if path.is_file():
                    self.assertNotIn(MARKER.encode(), path.read_bytes())
            return state["total_tokens"], wake["execution"]

    def test_watch_uses_one_total_per_call(self):
        report = dict(input_tokens=120, cached_input_tokens=80, output_tokens=10, total_tokens=130)
        total, run = self._watch(report, report)
        self.assertEqual(total, 260)
        self.assertEqual(run["token_usage"]["total_tokens"], 260)
        self.assertEqual(run["token_usage"]["cached_input_tokens"], 160)
        self.assertFalse(run.get("incomplete_token_calls"))
        # Provider totals can include units outside of the two reported sides.
        total, run = self._watch(dict(RAW, total_tokens=12), MappingProxyType(RAW))
        self.assertEqual(run["token_usage"], dict(input_tokens=8, output_tokens=6, cached_input_tokens=2,
                                                   total_tokens=19))
        self.assertEqual(total, 19)

    def test_partial_usage_is_not_a_complete_total(self):
        for reports, expected, incomplete in (
            (({"output_tokens": 2}, COUNTS), 9, 1), ((COUNTS, {"output_tokens": 2}), 9, 1),
            (({"input_tokens": 3}, {"output_tokens": 2}), 5, 2),
            (({MARKER: 31}, {"total_tokens": True, "input_tokens": -1}), 0, 2),
            ((None, {"cached_input_tokens": 9}), 0, 2),
            (({"total_tokens": 0}, {"total_tokens": 0}), 0, 0),
        ):
            with self.subTest(usage=reports):
                total, run = self._watch(*reports)
                self.assertEqual(total, expected)
                self.assertEqual(run.get("incomplete_token_calls", 0), incomplete)
                if incomplete:
                    self.assertNotIn("total_tokens", run.get("token_usage", {}))
                else:
                    self.assertEqual(run["token_usage"]["total_tokens"], expected)

    def test_failed_stream_does_not_charge_a_previous_report(self):
        class BrokenProvider:
            last_usage = None

            def stream(self, messages):
                if self.last_usage is None:
                    self.last_usage = deepcopy(RAW)
                    yield "first"
                    return
                if messages:
                    self.last_usage = dict(total_tokens=5)
                raise RuntimeError("interrupted")

        provider = watch.CountingProvider(BrokenProvider())
        self.assertEqual(list(provider.stream([])), ["first"])
        self.assertEqual(provider.last_usage, COUNTS)
        with self.assertRaises(RuntimeError):
            list(provider.stream([]))
        self.assertIsNone(provider.last_usage)
        with self.assertRaises(RuntimeError):
            list(provider.stream(["new report"]))
        self.assertEqual(provider.last_usage, {"total_tokens": 5})
        self.assertEqual(provider.call_count, 3)
        self.assertEqual(provider.known_tokens, 12)
        self.assertEqual(provider.incomplete_token_calls, 1)
        self.assertNotIn("total_tokens", provider.token_usage)
