"""Exercise the planning skill's shell examples without evaluating shell input or calling a model."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import re
import shlex
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from palamedes import build_parser
from palamedes_sdk.context_binding import context_binding
from palamedes_sdk.local_files import write_new_json
from palamedes_sdk.quant_planning import comparison_context
from palamedes_sdk.quant_research import comparison_observations
from palamedes_sdk.storage_reconciliation import check_storage_snapshot, storage_snapshot
from test_candidate_limit import REQUEST
from test_expert_prompt import RecordingProvider
from test_observation_set import cite_all
from test_quant_handoff import inventory
from test_storage_reconciliation import CUTOFF, PRIVATE, as_observation, assessment


REFERENCES = Path(__file__).resolve().parents[1] / "skills/palamedes-plan-intelligence/references"


def command_lines(name):
    text = (REFERENCES / name).read_text(encoding="utf-8")
    for block in re.findall(r"```sh\n(.*?)```", text, flags=re.S):
        for line in block.replace("\\\n", " ").splitlines():
            if line.startswith(("python3 -m palamedes ", "set -- ")):
                yield shlex.split(line)


class PlanningSkillTests(unittest.TestCase):
    def test_workspace_examples_parse(self):
        parser = build_parser()
        commands = set()
        for tokens in command_lines("prompt-templates.md"):
            args = parser.parse_args(["75" if item == "<confidence>" else item for item in tokens[3:]])
            commands.add(args.command)
        self.assertTrue({"plan", "replan", "insight", "review", "ideate", "evidence", "hypothesis"} <= commands)

    def test_documented_review_checks_both_producers_and_never_issues_authority(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        host = inventory()
        series = (host.base, host.latest, host.late)
        result = host.compare(*series)
        pair = comparison_observations(result, series, **host.query)
        text = comparison_context(result, series, evidence=pair, **host.query)
        data = storage_snapshot(assessment(), **PRIVATE)
        storage = as_observation(check_storage_snapshot(data, cutoff=CUTOFF, share=True, record=lambda _: None))
        write_new_json(root / "pair.json", pair.to_dict())
        write_new_json(root / "storage.json", storage.to_dict())
        write_new_json(root / "mission.json", {"mission": REQUEST})
        (root / "request.txt").write_text(REQUEST, encoding="utf-8")
        (root / "calculation.json").write_text(text, encoding="utf-8")
        binding = context_binding("quant", text, pair)
        shared = []
        commands = []
        versions = {}
        parser = build_parser()
        for tokens in command_lines("module-planning.md"):
            if tokens[:2] == ["set", "--"]:
                shared = [binding if arg == "$binding" else arg for token in tokens[2:]
                          for arg in (shared if token == "$@" else [token])]
                continue
            flags = [item for token in tokens[3:] for item in (shared if token == "$@" else [token])]
            redirect = flags[-1] if flags[-2] == ">" else None
            if redirect:
                flags = flags[:-2]
            self.assertIn(redirect, (None, "preview.json", "receipt.json"))
            self.assertIn(flags[0], ("evidence-verify", "prompt-preview", "planning-brief", "planning-verify"))
            args = parser.parse_args([str(root / arg) if arg in {
                "mission.json", "request.txt", "pair.json", "storage.json", "calculation.json", "preview.json",
                "generation.json", "review", "receipt.json",
            } else arg for arg in flags])
            stream = StringIO()
            with redirect_stdout(stream), patch("palamedes_planning_brief.provider_from_config") as create:
                if args.command == "planning-brief":
                    preview = json.loads((root / "preview.json").read_text(encoding="utf-8"))
                    terms = [entry["term"] for entry in preview["guidance"]["techniques"]]
                    self.assertEqual(len(terms), 6)
                    self.assertEqual(preview["source_count"], 3)
                    self.assertEqual(preview["calls"]["with_repair"], 9)
                    provider = RecordingProvider([
                        {"text": "criteria"}, dict.fromkeys(terms, "check"), {"terms": terms[3:]},
                        {"text": "Apply " + ", ".join(terms[3:])}, {"pass": True, "issues": []},
                    ])
                    cite_all(provider.payloads[-1], [*pair.checked_observations(), storage.checked_observation()])
                    create.return_value = provider
                    self.assertEqual(args.output, str(root / "generation.json"))
                    self.assertEqual(args.review_checkpoints, str(root / "review"))
                args.func(args)
                self.assertEqual(create.call_count, int(args.command == "planning-brief"))
            commands.append(args.command)
            data = json.loads(stream.getvalue())
            if args.command == "evidence-verify":
                self.assertFalse((root / "preview.json").exists())
                self.assertEqual(data["source_count"], 3)
                self.assertTrue(data["source_policy_checked"])
                self.assertFalse(data["receipt_ids_checked"])
                self.assertFalse(data["execution_authority_issued"])
                incoming = data["evidence_summary"]
            if args.command == "prompt-preview" and args.module != "planning":
                versions[args.module] = data["module_version"]
                self.assertEqual(data["depth"], 2)
                self.assertFalse(data["execution_authority_issued"])
            if redirect:
                write_new_json(root / redirect, data)
        self.assertEqual(versions, {"collection": "1", "quant": "3"})
        self.assertEqual(commands, ["prompt-preview"] * 3 + [
            "evidence-verify", "prompt-preview", "planning-brief", "planning-verify",
        ])
        self.assertEqual(len(list((root / "review").glob("*.json"))), 5)
        self.assertEqual(data["review_summary"]["selected_terms"], terms[3:])
        sources = data["evidence_summary"]["direct_sources"]
        self.assertEqual(data["evidence_summary"], dict(incoming, supplied_evidence_checked=True))
        self.assertEqual([item["domain"] for item in sources], ["quant", "quant", "collection"])
        self.assertEqual([item["required_checks"] for item in sources], [[], [], ["storage_reconciliation_counts"]])
        self.assertEqual(sources[-1]["input_checks"], ["storage_reconciliation_counts", "storage_assessment_at_cutoff"])
        self.assertFalse(data["evidence_summary"]["producer_checks_repeated"])
        self.assertEqual(data["call_count"], 7)
        self.assertFalse(data["execution_authority_issued"])
        for key in ("valid", "preview_checked", "inputs_checked", "context_checked", "evidence_checked",
                    "context_binding_checked", "source_policy_checked"):
            self.assertTrue(data[key])
