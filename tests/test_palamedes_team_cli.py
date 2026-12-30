#!/usr/bin/env python3
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import palamedes


class PalamedesTeamCliTests(unittest.TestCase):
    def run_team_cli(self, state, *args):
        return subprocess.run(
            [sys.executable, "-X", "utf8", "-B", palamedes.__file__, "team", *args, "--state", state],
            cwd=state.parent, capture_output=True, encoding="utf-8", timeout=30,
        )

    def test_claim_conflicts_keep_the_ledger_and_report_only_the_reason(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "team.json"
            owner = ["--mission-id", "plan", "--agent-id", "planner"]
            first = self.run_team_cli(state, "claim", *owner)
            self.assertEqual(first.returncode, 0, first.stderr)
            saved = state.read_bytes()
            duplicate = self.run_team_cli(state, "claim", *owner)
            self.assertEqual(duplicate.returncode, 0, duplicate.stderr)
            self.assertEqual(json.loads(duplicate.stdout), json.loads(first.stdout))
            self.assertEqual(state.read_bytes(), saved)
            other = ["--mission-id", "plan", "--agent-id", "reader"]
            for args, reason in [
                (["claim", *owner, "--expected-world-version", "0"], "stale world version: expected 0, current 1"),
                (["claim", *other], "mission plan is already claimed by planner"),
                (["release", *other], "mission plan is owned by planner, not reader"),
            ]:
                with self.subTest(args=args):
                    failed = self.run_team_cli(state, *args)
                    self.assertEqual(failed.returncode, 1)
                    self.assertEqual(failed.stdout, "")
                    self.assertEqual(failed.stderr, reason + "\n")
                    self.assertEqual(state.read_bytes(), saved)
            recovered = self.run_team_cli(state, "release", *owner, "--expected-world-version", "1")
            self.assertEqual(recovered.returncode, 0, recovered.stderr)
            self.assertEqual(json.loads(recovered.stdout)["world_version"], 2)

    def test_stale_observation_does_not_disclose_payload(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "team.json"
            payload = json.dumps({
                "observation_id": "fact-1", "agent_id": "collector", "agent_role": "researcher",
                "content": "private note", "source": "source", "observation_surface": "artifact",
            })
            args = ["observe", "--payload-json", payload]
            self.assertEqual(self.run_team_cli(state, *args).returncode, 0)
            saved = state.read_bytes()
            for options, reason in [
                (["--expected-world-version", "0"], "stale world version: expected 0, current 1"),
                ([], "duplicate observation_id: fact-1"),
            ]:
                failed = self.run_team_cli(state, *args, *options)
                self.assertEqual((failed.returncode, failed.stdout, failed.stderr), (1, "", reason + "\n"))
                self.assertEqual(state.read_bytes(), saved)

    def test_conflict_output_keeps_identifiers_on_one_line(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "team.json"
            args = ["claim", "--mission-id", "plan", "--agent-id"]
            owner = "담당\n자\x1b[31m"
            self.assertEqual(self.run_team_cli(state, *args, owner).returncode, 0)
            failed = self.run_team_cli(state, *args, "reader")
            self.assertEqual(failed.stderr, "mission plan is already claimed by 담당\\n자\\x1b[31m\n")
            self.assertEqual(json.loads(state.read_bytes())["missions"][0]["agent_id"], owner)

    def test_sdk_keeps_typed_conflicts(self):
        with tempfile.TemporaryDirectory() as folder:
            store = palamedes.team_cognition_store(Path(folder) / "team.json")
            store.claim_mission("work", "one")
            with self.assertRaises(RuntimeError) as raised:
                store.claim_mission("work", "two")
            self.assertEqual(type(raised.exception).__name__, "TeamCognitionConflict")

    def test_unexpected_team_errors_are_not_conflicts(self):
        store = palamedes.team_cognition_store(Path("unused.json"))
        with patch.object(type(store), "snapshot", side_effect=RuntimeError("unexpected")):
            with self.assertRaisesRegex(RuntimeError, "unexpected"):
                self.run_command(["team", "snapshot"])

    def test_only_missing_ledger_allows_source_fallback(self):
        missing = ModuleNotFoundError(name="palamedes_sdk._filelock")
        with patch("builtins.__import__", side_effect=missing) as loader:
            with self.assertRaises(ModuleNotFoundError) as raised:
                palamedes.team_cognition_store(Path("unused.json"))
        self.assertIs(raised.exception, missing)
        loader.assert_called_once()

    def run_command(self, arguments):
        args = palamedes.build_parser().parse_args(arguments)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            args.func(args)
        return json.loads(output.getvalue())

    def test_official_cli_records_and_reads_shared_team_state(self):
        with tempfile.TemporaryDirectory() as tempdir:
            state = str(Path(tempdir) / "team.json")
            observed = self.run_command(
                [
                    "team",
                    "observe",
                    "--state",
                    state,
                    "--payload-json",
                    json.dumps(
                        {
                            "observation_id": "obs-cli-core",
                            "agent_id": "research-agent",
                            "agent_role": "researcher",
                            "content": "Observed implementation behavior.",
                            "source": "repository",
                            "observation_surface": "current commit",
                        }
                    ),
                ]
            )
            claimed = self.run_command(
                [
                    "team",
                    "claim",
                    "--state",
                    state,
                    "--mission-id",
                    "mission-core-cli",
                    "--agent-id",
                    "implementation-agent",
                ]
            )
            snapshot = self.run_command(["team", "snapshot", "--state", state])

        self.assertTrue(observed["ok"])
        self.assertEqual(claimed["record"]["agent_id"], "implementation-agent")
        self.assertEqual(snapshot["state"]["world_version"], 2)
        self.assertEqual(snapshot["state"]["observations"][0]["observation_id"], "obs-cli-core")

    def test_official_cli_runs_blind_commit_reveal_round(self):
        with tempfile.TemporaryDirectory() as tempdir:
            state = str(Path(tempdir) / "team.json")
            self.run_command(
                [
                    "team",
                    "round-begin",
                    "--state",
                    state,
                    "--payload-json",
                    json.dumps(
                        {
                            "round_id": "round-cli",
                            "question": "What should we notice next?",
                            "participant_ids": ["agent-a", "agent-b"],
                        }
                    ),
                ]
            )
            candidates = {
                "agent-a": ({"mission": "Explore silent users"}, "nonce-a"),
                "agent-b": ({"mission": "Explore hand-off rituals"}, "nonce-b"),
            }
            for agent_id, (candidate, nonce) in candidates.items():
                hashed = self.run_command(
                    [
                        "team",
                        "candidate-hash",
                        "--state",
                        state,
                        "--payload-json",
                        json.dumps({"candidate": candidate, "nonce": nonce}),
                    ]
                )
                self.run_command(
                    [
                        "team",
                        "candidate-commit",
                        "--state",
                        state,
                        "--payload-json",
                        json.dumps(
                            {
                                "round_id": "round-cli",
                                "agent_id": agent_id,
                                "commitment": hashed["commitment"],
                            }
                        ),
                    ]
                )
            for agent_id, (candidate, nonce) in candidates.items():
                self.run_command(
                    [
                        "team",
                        "candidate-reveal",
                        "--state",
                        state,
                        "--payload-json",
                        json.dumps(
                            {
                                "round_id": "round-cli",
                                "agent_id": agent_id,
                                "candidate": candidate,
                                "nonce": nonce,
                            }
                        ),
                    ]
                )
            snapshot = self.run_command(["team", "snapshot", "--state", state])

        round_state = snapshot["state"]["exploration_rounds"][0]
        self.assertEqual(round_state["phase"], "ready")
        self.assertEqual(len(round_state["reveals"]), 2)


if __name__ == "__main__":
    unittest.main()
