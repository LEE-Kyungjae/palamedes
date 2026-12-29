"""Exercise the real planner CLI over loopback using deterministic model replies."""

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, write_generation
from palamedes_sdk.expert_domains import PLANNING
from palamedes_sdk.expert_prompt import expert_prompt, load_techniques, refine_prompt
from test_expert_prompt import RecordingProvider
from test_observation_set import cite_all, example_set
from test_palamedes_planning_brief import direction_brief
from test_planning_evidence import cite, local_observation


CLI = Path(__file__).resolve().parents[1] / "palamedes.py"
TABLE = """domain\tterm\tcues\taction\tcheck\tsource
planning\tScope Control\t범위 합의\tSet scope\tConfirm omissions\tmanual
verification\tRegression Testing\t회귀 검사\tReplay prior failures\tCheck controls\tmanual
foreign\tUnrelated Term\t회귀 검사\tother\tother\tprivate reference
"""


class ExpertCliTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.mission = self.root / "mission.json"
        self.mission.write_text(json.dumps({"mission": "범위 합의, 회귀 검사와 백테스트"}), encoding="utf-8")
        self.table = self.root / "terms.tsv"
        self.table.write_text(TABLE, encoding="utf-8")
        self.output = self.root / "brief.json"
        self.calls = []
        self.responses = [direction_brief("draft"), direction_brief("final")]
        calls, responses = self.calls, self.responses

        class Provider(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                calls.append(json.loads(message["messages"][-1]["content"]))
                if not responses:
                    self.send_error(400, "Unexpected call")
                    return
                event = {"choices": [{"delta": {"content": json.dumps(responses.pop(0))}}],
                         "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}}
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(("data: " + json.dumps(event) + "\n\ndata: [DONE]\n\n").encode())

        server = HTTPServer(("127.0.0.1", 0), Provider)
        self.endpoint = f"http://127.0.0.1:{server.server_port}/v1"
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def cli(self, *extra, success=True):
        env = dict(os.environ, PALAMEDES_TEST_KEY="", NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
        response = subprocess.run(
            [sys.executable, "-B", str(CLI), "planning-brief", "--mission", str(self.mission),
             "--planning-stage", "direction", "--provider", "openai-compatible", "--model", "test",
             "--provider-base-url", self.endpoint, "--provider-api-key-env", "PALAMEDES_TEST_KEY",
             "--output", str(self.output), *extra],
            env=env, cwd=self.root, capture_output=True, timeout=20, text=True,
        )
        if success:
            self.assertEqual(response.returncode, 0, response.stderr)
            return json.loads(response.stdout)
        self.assertNotEqual(response.returncode, 0)
        self.assertNotIn("Traceback", response.stderr)
        return response.stderr

    def test_diagnostic_review_and_replay(self):
        from test_quant_handoff import cli

        term = "Point-in-Time Analysis"
        self.mission.write_text(json.dumps({"mission": "백테스트 결과가 달라진 원인을 검증해"}), encoding="utf-8")
        args = ("--expert-depth", "2", "--expert-diagnostic", "--expert-domain", "quant")
        preview = cli(self.root, "prompt-preview", "--mission", self.mission, *args)
        self.assertTrue(preview["diagnostic"])
        self.assertEqual(preview["calls"]["with_repair"], 8)
        self.assertIn("depth", self.cli("--expert-diagnostic", success=False))
        self.assertIn("depth", self.cli("--expert-diagnostic", "--expert-depth", "0", success=False))
        self.assertFalse(self.calls)
        self.responses[:0] = [
            {"text": "Check for a late revision or a later first capture."},
            {term: "Compare publication and collection times with the cutoff."},
            {"text": f"Use {term}. A late revision explains the difference."},
            {"pass": False, "issues": ["Unsupported cause. Compare with a fixed capture."]},
            {"text": f"Use {term} to replay a fixed capture. If it still differs, test for another cause."},
            {"pass": True, "issues": []},
        ]
        summary = self.cli(*args, "--max-calls", "8")
        self.assertTrue(summary["diagnostic_reviewed"])
        self.assertIn("unsupported causes", self.calls[3]["instruction"])
        self.assertEqual(self.calls[3]["instruction"], self.calls[5]["instruction"])
        self.assertEqual(self.calls[4]["issues"], ["Unsupported cause. Compare with a fixed capture."])
        for call in self.calls[-2:]:
            self.assertIn("replay a fixed capture", call["expert_prompt"]["reviewed_prompt"])
        self.assertTrue(self.verify_saved(summary)["diagnostic_reviewed"])
        self.assertEqual(len(self.calls), 8)

    def test_shortlist_budget_checkpoint_and_verified_candidates(self):
        steps = self.root / "steps"
        args = ("--expert-domain", "verification", "--expert-domain", "quant", "--expert-depth", "2",
                "--expert-catalog", str(self.table), "--expert-term-limit", "1")
        preview = subprocess.run(
            [sys.executable, "-B", str(CLI), "prompt-preview", "--mission", str(self.mission), *args],
            text=True, capture_output=True, timeout=20, cwd=self.root,
        )
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertEqual(json.loads(preview.stdout)["calls"]["minimum"], 7)
        self.assertIn("budget", self.cli(*args, "--max-calls", "6", success=False))
        self.assertFalse(self.calls)
        self.assertFalse(self.output.exists())
        selected = "Point-in-Time Analysis"
        self.responses[:0] = [
            {"text": "Identify the observation cutoff"},
            {"Regression Testing": "repeat the check", "Scope Control": "choose the scope",
             selected: "use known data only"},
            {"terms": [selected]}, {"text": f"Use {selected} to exclude future data."},
            {"pass": True, "issues": []},
        ]
        summary = self.cli(*args, "--max-calls", "7", "--review-checkpoints", str(steps))
        self.assertEqual(summary["reviewed_terms"], [selected])
        self.assertEqual(len(summary["receipt"]["terms"]), 3)
        self.assertTrue((steps / "03-D2b.json").is_file())
        for payload in self.calls[3:5]:
            self.assertEqual(payload["meanings"], {selected: "use known data only"})
        for payload in self.calls[5:]:
            self.assertEqual([t["term"] for t in payload["expert_prompt"]["techniques"]], [selected])
        self.assertEqual(self.verify_saved(summary)["reviewed_terms"], [selected])
        self.assertEqual(len(self.calls), 7)

    def test_domain_opt_in_and_receipt(self):
        summary = self.cli("--expert-catalog", str(self.table), "--expert-domain", "verification",
                           "--expert-domain", "quant", "--max-calls", "2")
        self.assertEqual(len(self.calls), 2)
        output = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(summary["receipt"]["output_id"], fingerprint(output))
        self.assertEqual(summary["receipt_id"], fingerprint(summary["receipt"]))
        self.assertEqual(summary["receipt"]["terms"],
                         ["Scope Control", "Regression Testing", "Point-in-Time Analysis"])
        for payload in self.calls:
            self.assertEqual(payload["expert_prompt"], output["expert_prompt"])
            self.assertNotIn("private reference", str(payload))
        self.assertEqual(summary["call_count"], len(self.calls))

    def test_structured_mission_uses_same_domains_as_sdk(self):
        mission = {"mission": {"mission": "백테스트와 수집 체계 검토",
                               "consequential_choice": "sequence: pilot first",
                               "success_signal": "Two successful trials.",
                               "non_goals": ["의존성"]}}
        self.mission.write_text(json.dumps(mission), encoding="utf-8")
        summary = self.cli("--expert-domain", "quant", "--expert-domain", "collection", "--max-calls", "2")
        self.assertTrue(self.verify_saved(summary)["mission_checked"])
        result = generate_planning_brief(mission, RecordingProvider([]), planning_stage="direction",
                                         supporting_domains=("quant", "collection"), max_calls=2)
        self.assertEqual(set(summary["receipt"]["terms"]), {"Decision Gate", "Point-in-Time Analysis",
                                                           "Source Capture"})
        for payload in self.calls:
            self.assertEqual(payload["expert_prompt"], result["expert_prompt"])
            self.assertEqual(payload["mission"], mission["mission"])

    def verify_saved(self, summary, *, success=True):
        path = self.root / "receipt.json"
        path.write_text(json.dumps(summary), encoding="utf-8")
        response = subprocess.run(
            [sys.executable, "-B", str(CLI), "planning-verify", "--generation", str(self.output),
             "--receipt", str(path), "--mission", str(self.mission)],
            cwd=self.root, capture_output=True, timeout=20, text=True,
        )
        if success:
            self.assertEqual(response.returncode, 0, response.stderr)
            return json.loads(response.stdout)
        self.assertNotEqual(response.returncode, 0)
        self.assertNotIn("Traceback", response.stderr)
        return response.stderr

    def test_verified_input_and_offline_replay(self):
        evidence = self.root / "source.json"
        source = local_observation()
        evidence.write_text(json.dumps(vars(source)), encoding="utf-8")
        cite(self.responses[1], source.checked_observation())
        summary = self.cli("--evidence", str(evidence), "--expert-domain", "quant")
        self.assertEqual(summary["parents"], [source.receipt])
        report = self.verify_saved(summary)
        self.assertTrue(report["mission_checked"])
        self.assertEqual(report["domains"], ["inventory", "planning"])
        self.assertNotIn("private-path", str([self.calls, report, summary]))
        self.assertIn("chain", self.verify_saved(dict(summary, parents=[]), success=False))
        self.assertIn("ID mismatch", self.verify_saved(dict(summary, receipt_id="wrong"), success=False))
        output = json.loads(self.output.read_text(encoding="utf-8"))
        output["planning_brief"]["outcome"] = "modified"
        self.output.write_text(json.dumps(output), encoding="utf-8")
        self.assertIn("upstream", self.verify_saved(summary, success=False))
        self.assertEqual(len(self.calls), 2)

    def test_quant_input_through_planning_and_independent_evidence_replay(self):
        from palamedes_sdk.modules import ObservationSet
        from test_quant_handoff import cli, inventory, request

        host = inventory()
        pair = self.root / "observations.json"
        source, comparison = self.root / "private.json", self.root / "comparison.json"
        write_generation(source, request(host))
        result = cli(self.root, "quant-compare", "--input", source, "--output", comparison)
        self.assertEqual(result["difference"], "5")
        cli(self.root, "quant-verify", "--input", source, "--report", comparison, "--export-evidence", pair)
        saved = json.loads(pair.read_text(encoding="utf-8"))
        observations = ObservationSet.from_dict(saved).checked_observations("quant")
        cite_all(self.responses[-1], observations)
        settings = ("--evidence", pair, "--expert-domain", "quant", "--evidence-from", "quant", "2")
        preview = cli(self.root, "prompt-preview", "--mission", self.mission,
                      "--planning-stage", "direction", *settings)
        self.assertEqual(preview["source_count"], 2)
        self.assertTrue(preview["source_policy_checked"])
        self.assertNotIn(observations[0]["statement"], json.dumps(preview, ensure_ascii=False))
        expected = self.root / "preview.json"
        write_generation(expected, preview)
        self.assertFalse(self.calls)
        summary = self.cli(*settings, "--expect-preview", expected)
        for key in ("input_id", "parent_ids", "request_id", "guidance_id"):
            self.assertEqual(summary["receipt"][key], preview[key])
        self.assertEqual(summary["receipt"]["terms"], ["Point-in-Time Analysis"])
        for payload in self.calls:
            self.assertEqual(payload["source_observations"], observations)
            for private in ("storage_uri", "difference", host.late.point["evidence_id"]):
                self.assertNotIn(private, json.dumps(payload))

        receipt = self.root / "summary.json"
        write_generation(receipt, summary)
        verify = ["planning-verify", "--generation", self.output, "--receipt", receipt, "--mission", self.mission]
        checked = cli(self.root, *verify, "--evidence", pair)
        self.assertTrue(checked["evidence_checked"])
        self.assertEqual(checked["domains"], ["collection", "quant", "collection", "quant", "planning"])
        self.assertFalse(checked["execution_authority_issued"])
        first, second = self.root / "first.json", self.root / "second.json"
        for path, item in zip((first, second), saved["observations"]):
            write_generation(path, item)
        self.assertTrue(cli(self.root, *verify, "--evidence", first, "--evidence", second)["evidence_checked"])
        cli(self.root, *verify, "--evidence", second, "--evidence", first, success=False)
        cli(self.root, *verify, "--evidence", second, success=False)
        self.assertEqual(len(self.calls), 2)

    def test_preview_detects_drift_before_any_calls_and_checkpoint_creation(self):
        from test_quant_handoff import cli

        files = [self.root / name for name in ("first.json", "second.json")]
        pair = example_set()
        for path, observation in zip(files, pair.observations):
            write_generation(path, observation.to_dict())
        context = self.root / "context.txt"
        context.write_text("private-token", encoding="utf-8")
        args = ("--context-file", context, "--evidence", files[0], "--evidence", files[1])
        policy = ("--evidence-from", "inventory", "1")
        preview = cli(self.root, "prompt-preview", "--mission", self.mission,
                      "--planning-stage", "direction", *args, *policy)
        expected = self.root / "expected.json"
        write_generation(expected, preview)
        steps = self.root / "review"
        for changed in (args, (*args, *policy, "--max-calls", "3"), (*args, *policy, "--plan-scale", "decision"),
                        (*args, *policy, "--expert-domain", "quant"), (*args[2:], *policy),
                        (*args, *policy, "--evidence-from", "inventory", "2"),
                        (*args[:2], *args[-2:], *args[2:4], *policy)):
            with self.subTest(changed=changed):
                error = self.cli(*changed, "--expect-preview", expected, "--review-checkpoints", steps,
                                 success=False)
                self.assertIn("expected preview", error)
                self.assertNotIn("private-token", error)
        self.assertFalse(self.calls)
        self.assertFalse(steps.exists())
        self.assertFalse(self.output.exists())
        cite_all(self.responses[-1], pair.checked_observations())
        summary = self.cli(*args, *policy, "--expect-preview", expected)
        self.assertEqual(summary["receipt"]["input_id"], preview["input_id"])
        self.assertEqual(len(self.calls), 2)

    def test_evidence_source_allowlist_precedes_provider_and_replays(self):
        from test_quant_handoff import cli

        pair = example_set()
        path = self.root / "sources.json"
        write_generation(path, pair.to_dict())
        wrong = ("--evidence-from", "inventory", "2")
        allowed = (*wrong, "--evidence-from", "inventory", "1")
        self.assertIn("upstream", self.cli(*allowed, success=False))
        self.assertIn("upstream", self.cli("--evidence", path, *wrong, "--expert-depth", "4", success=False))
        self.assertFalse(self.calls)
        self.assertFalse(self.output.exists())
        cite_all(self.responses[-1], pair.checked_observations())
        summary = self.cli("--evidence", path, *allowed)
        self.assertTrue(summary["source_policy_checked"])
        receipt = self.root / "summary.json"
        write_generation(receipt, summary)
        verify = ["planning-verify", "--generation", self.output, "--receipt", receipt]
        self.assertIn("upstream", cli(self.root, *verify, *wrong, success=False))
        self.assertNotIn("source_policy_checked", cli(self.root, *verify))
        result = cli(self.root, *verify, "--evidence", path, *allowed)
        self.assertTrue(result["source_policy_checked"])
        self.assertTrue(result["evidence_checked"])
        self.assertEqual(len(self.calls), 2)

    def test_repeated_sources_and_offline_verification_with_shared_ancestors(self):
        pair = example_set()
        options = []
        for i, source in enumerate(pair.observations):
            path = self.root / f"source-{i}.json"
            path.write_text(json.dumps(source.to_dict()), encoding="utf-8")
            options.extend(["--evidence", str(path)])
        cite_all(self.responses[-1], pair.checked_observations())
        summary = self.cli(*options)
        self.assertEqual(summary["parents"], pair.receipts())
        self.assertEqual(self.verify_saved(summary)["domains"], ["inventory"] * 3 + ["planning"])
        for payload in self.calls:
            self.assertEqual(payload["source_observations"], pair.checked_observations())
            self.assertNotIn("original-path", str(payload))
        self.assertIn("chain", self.verify_saved(dict(summary, parents=pair.receipts()[1:]), success=False))
        self.assertEqual(len(self.calls), 2)

    def test_observation_set_file_rejects_incomplete_or_duplicate_input_before_calls(self):
        pair = example_set()
        path = self.root / "pair.json"
        args = ["--evidence", str(path)]
        packet = pair.to_dict()
        for bad in (dict(packet, observations=packet["observations"][:1]), dict(packet, contract="unknown"),
                    dict(packet, output={}), dict(packet, observation={})):
            path.write_text(json.dumps(bad), encoding="utf-8")
            self.cli(*args, success=False)
        path.write_text(json.dumps(packet), encoding="utf-8")
        self.assertIn("Duplicate", self.cli(*args, *args, success=False))
        self.assertFalse(self.calls)
        self.assertFalse(self.output.exists())
        cite_all(self.responses[-1], pair.checked_observations())
        summary = self.cli(*args)
        self.assertTrue(self.verify_saved(summary)["valid"])
        self.assertEqual(len(self.calls), 2)

    def test_missing_or_altered_observation_stops_before_provider(self):
        evidence = self.root / "source.json"
        source = local_observation()
        source.output["note"] = "edited"
        for value in (vars(source), {}, {"parents": "invalid"}, []):
            with self.subTest(value=value):
                evidence.write_text(json.dumps(value), encoding="utf-8")
                self.cli("--evidence", str(evidence), success=False)
                self.assertFalse(self.output.exists())
                self.assertFalse(self.calls)

    def test_reduced_observation_file_and_ambiguous_input(self):
        source = local_observation()
        packet = source.export_observation()
        evidence = self.root / "observation.json"
        evidence.write_text(json.dumps(dict(packet, output=source.output)), encoding="utf-8")
        self.assertIn("Ambiguous", self.cli("--evidence", str(evidence), success=False))
        self.assertFalse(self.calls)
        evidence.write_text(json.dumps(packet), encoding="utf-8")
        cite(self.responses[1], packet["observation"])
        summary = self.cli("--evidence", str(evidence))
        self.assertTrue(self.verify_saved(summary)["valid"])
        for path in (evidence, self.output):
            self.assertNotIn("private-path", path.read_text(encoding="utf-8"))
        self.assertEqual(len(self.calls), 2)

    def test_unverified_revision_is_never_published(self):
        evidence = self.root / "source.json"
        evidence.write_text(json.dumps(vars(local_observation())), encoding="utf-8")
        error = self.cli("--evidence", str(evidence), success=False)
        self.assertIn("knowledge_ledger", error)
        self.assertEqual(len(self.calls), 2)
        self.assertFalse(self.output.exists())

    def test_replay_without_parent_uses_no_extra_calls(self):
        summary = self.cli("--expert-depth", "0")
        self.assertEqual(self.verify_saved(summary)["domains"], ["planning"])
        self.mission.write_text(json.dumps({"mission": "changed"}), encoding="utf-8")
        self.assertIn("Mission record mismatch", self.verify_saved(summary, success=False))
        self.assertEqual(len(self.calls), 2)

    def test_default_does_not_load_other_domains(self):
        self.cli("--expert-catalog", str(self.table))
        self.assertEqual([item["term"] for item in self.calls[0]["expert_prompt"]["techniques"]],
                         ["Scope Control"])

    def test_bypass_skips_catalog_and_extra_calls(self):
        summary = self.cli("--expert-depth", "0", "--expert-catalog", "unavailable.tsv")
        self.assertEqual(summary["receipt"]["terms"], [])
        self.assertEqual(len(self.calls), 2)
        self.assertNotIn("expert_prompt", self.calls[0])

    def test_request_exclusion_skips_explicit_review_depth(self):
        self.mission.write_text(json.dumps({"mission": "용어 보강은 꺼. 백테스트를 검토해"}), encoding="utf-8")
        summary = self.cli("--expert-depth", "4", "--expert-domain", "quant", "--max-calls", "2")
        self.assertEqual(summary["receipt"]["terms"], [])
        self.assertEqual(self.verify_saved(summary)["call_count"], 2)
        for payload in self.calls:
            self.assertNotIn("expert_prompt", payload)
            self.assertEqual(payload["mission"]["mission"], "용어 보강은 꺼. 백테스트를 검토해")

    def test_revision_receipt_and_coverage_replay_with_no_provider_calls(self):
        self.responses[:0] = [{"text": "criteria"}, {"Point-in-Time Analysis": "cutoff"},
                              {"text": "missing term"}, {"pass": False, "issues": ["missing"]},
                              {"text": "Use Point-in-Time Analysis."}, {"pass": True, "issues": []}]
        summary = self.cli("--expert-depth", "2", "--expert-domain", "quant", "--max-calls", "8")
        result = json.loads(self.output.read_text(encoding="utf-8"))
        review = result["expert_review"]
        self.assertEqual(review["selected"], "D7")
        self.assertEqual(review["candidates"]["D5"]["missing_terms"], ["Point-in-Time Analysis"])
        self.assertEqual(review["candidates"]["D7"]["missing_terms"], [])
        self.assertEqual(self.verify_saved(summary)["call_count"], 8)
        result["expert_stages"]["D2"]["Point-in-Time Analysis"] = "different"
        self.output.write_text(json.dumps(result), encoding="utf-8")
        summary["receipt"]["output_id"] = fingerprint(result)
        summary["receipt_id"] = fingerprint(summary["receipt"])
        self.assertIn("review record mismatch", self.verify_saved(summary, success=False))
        self.assertEqual(len(self.calls), 8)

    def test_review_and_usage(self):
        self.responses[:0] = [{"text": "criteria"}, {"Point-in-Time Analysis": "cutoff"},
                              {"text": "Apply Point-in-Time Analysis at the cutoff."},
                              {"pass": True, "issues": []}]
        summary = self.cli("--expert-depth", "2", "--expert-domain", "quant", "--max-calls", "6")
        self.assertEqual([item.get("stage") for item in self.calls], ["D1", "D2", "D5", "D6", None, None])
        self.assertEqual(summary["call_count"], 6)
        output = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(len(output["provider_usage"]), 6)
        self.assertEqual(output["expert_prompt"]["reviewed_prompt"], output["expert_stages"]["D5"]["text"])

    def test_refuse_bad_input_before_a_model_call(self):
        for flags, message in [
            (["--max-calls", "1"], "budget"),
            (["--max-calls", "5", "--expert-depth", "2", "--expert-domain", "quant"], "budget"),
            (["--expert-domain", "misspelled"], "domain"),
            (["--expert-catalog", "absent.tsv"], "catalog"),
        ]:
            with self.subTest(flags=flags):
                self.assertIn(message, self.cli(*flags, success=False).lower())
                self.assertEqual(self.calls, [])
                self.assertFalse(self.output.exists())
        self.output.write_text("preserved", encoding="utf-8")
        self.assertIn("already exists", self.cli(success=False))
        self.assertEqual(self.output.read_text(encoding="utf-8"), "preserved")
        self.assertEqual(self.calls, [])

    def test_budget_stops_before_an_unaffordable_retry(self):
        self.responses[:0] = [{"text": "criteria"}, {"Point-in-Time Analysis": "cutoff"},
                              {"text": "missing"}, {"pass": True, "issues": []}]
        error = self.cli("--expert-depth", "2", "--expert-domain", "quant", "--max-calls", "7", success=False)
        self.assertIn("budget", error)
        self.assertEqual(len(self.calls), 4)
        self.assertFalse(self.output.exists())

    def test_resume_after_budget_stop_preserves_usage_and_rechecks_before_planning(self):
        first, resumed = self.root / "first", self.root / "resumed"
        flags = ["--expert-depth", "2", "--expert-domain", "quant"]
        self.responses[:0] = [{"text": "criteria"}, {"Point-in-Time Analysis": "cutoff"},
                              {"text": "missing"}, {"pass": True, "issues": []},
                              {"text": "Apply Point-in-Time Analysis"}, {"pass": True, "issues": []}]
        self.cli(*flags, "--review-checkpoints", str(first), "--max-calls", "7", success=False)
        self.assertEqual([item["stage"] for item in self.calls], ["D1", "D2", "D5", "D6"])
        self.assertFalse(self.output.exists())
        saved = {path.name: path.read_bytes() for path in first.iterdir()}
        self.assertEqual(set(saved), {"01-D1.json", "02-D2.json", "03-D5.json", "04-D6.json"})
        if os.name == "posix":
            self.assertEqual(first.stat().st_mode & 0o077, 0)
            self.assertTrue(all(path.stat().st_mode & 0o077 == 0 for path in first.iterdir()))
        path = first / "04-D6.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(len(state["usage"]), 4)
        self.assertNotIn(self.endpoint, str(state))
        again = [*flags, "--resume-review", str(path), "--max-calls", "8"]
        for wrong in (["--model", "different"], ["--expert-depth", "3"], ["--plan-scale", "service"],
                      ["--review-checkpoints", str(first)], ["--max-calls", "6"]):
            with self.subTest(wrong=wrong):
                self.cli(*again, *wrong, success=False)
                self.assertEqual(len(self.calls), 4)
        summary = self.cli(*again, "--review-checkpoints", str(resumed))
        self.assertEqual({item.name for item in resumed.iterdir()}, {"05-D7.json", "06-D6b.json"})
        self.assertEqual({p.name: p.read_bytes() for p in first.iterdir()}, saved)
        self.assertEqual([item["stage"] for item in self.calls[4:6]], ["D7", "D6b"])
        self.assertEqual(summary["call_count"], 8)
        self.assertEqual(summary["review_resume"]["reused_calls"], 4)
        self.assertEqual(summary["review_resume"]["new_calls"], 4)
        output = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(output["provider_usage"][:4], state["usage"])
        self.assertEqual(self.verify_saved(summary)["review_resume"], summary["review_resume"])
        self.assertEqual(len(self.calls), 8)

    def test_checkpoint_preflight_and_malformed_response_do_not_overwrite_output(self):
        folder = self.root / "progress"
        base = ["--expert-domain", "quant", "--review-checkpoints", str(folder)]
        self.cli(*base, success=False)
        self.cli(*base, "--expert-depth", "2", "--max-calls", "5", success=False)
        self.assertFalse(folder.exists())
        self.assertFalse(self.calls)
        self.responses[:0] = [{"text": "criteria"}, {"unknown": "invalid"}]
        self.cli(*base, "--expert-depth", "2", success=False)
        self.assertEqual([p.name for p in folder.iterdir()], ["01-D1.json"])
        self.assertEqual(len(self.calls), 2)
        existing = (folder / "01-D1.json").read_bytes()
        self.cli(*base, "--expert-depth", "2", success=False)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual((folder / "01-D1.json").read_bytes(), existing)
        self.assertFalse(self.output.exists())


class ExpertSelectionTests(unittest.TestCase):
    def test_first_match_per_requested_domain_before_repeats(self):
        items = PLANNING + load_techniques(io.StringIO(TABLE))
        guidance = expert_prompt("회귀 검사와 Interface Contract, Dependency Mapping, Decision Gate",
                                 "planning", items, supporting_domains=("verification",))
        self.assertEqual([item["term"] for item in guidance["techniques"]],
                         ["Interface Contract", "Regression Testing", "Dependency Mapping"])

    def test_preserve_exclusions_and_no_embedded_identifiers(self):
        for request in ("no hypothesis", "do not use hypothesis", "hypothesis_test", "의존성 변경하지 말고",
                        "가설 용어 보강하지 마", "가설 원문 그대로", "가설을 추가하지 마"):
            self.assertEqual(expert_prompt(request, "planning", PLANNING), {}, request)

    def test_d6_cannot_count_prefixes_as_exact_terms(self):
        guidance = expert_prompt("승인 조건", "planning", PLANNING)
        stages = []

        def invoke(stage, inputs):
            stages.append(stage)
            return {"D1": {"text": "criteria"}, "D2": {"Decision Gate": "stop"},
                    "D5": {"text": "Verify Decision Gateway."}, "D6": {"pass": True, "issues": []},
                    "D7": {"text": "Decision Gate에서 승인 근거를 확인한다."},
                    "D6b": {"pass": True, "issues": []}}[stage]

        result = refine_prompt("승인 조건", guidance, invoke, depth=2)
        self.assertEqual(stages[-2:], ["D7", "D6b"])
        self.assertIn("Decision Gate에서", result["prompt"])

    def test_no_match_needs_only_two_calls(self):
        provider = RecordingProvider([])
        result = generate_planning_brief({"mission": "Dialogue"}, provider,
                                         planning_stage="direction", expert_depth=4, max_calls=2)
        self.assertEqual(result["call_count"], 2)

    def test_concurrent_results_never_replace_each_other_or_temp_files(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "brief.json"
            other = output.with_suffix(".json.tmp")
            other.write_text("preserve", encoding="utf-8")
            barrier = threading.Barrier(4)

            def writer(index):
                barrier.wait(timeout=5)
                try:
                    write_generation(output, {"index": index})
                    return index
                except ValueError:
                    return None

            with ThreadPoolExecutor(max_workers=4) as pool:
                written = [i for i in pool.map(writer, range(4)) if i is not None]
            self.assertEqual(written, [json.loads(output.read_text(encoding="utf-8"))["index"]])
            self.assertEqual(other.read_text(encoding="utf-8"), "preserve")
            self.assertEqual(set(Path(directory).iterdir()), {output, other})
