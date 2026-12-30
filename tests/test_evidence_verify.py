"""Check producer records before a consumer or Planning has run."""

from contextlib import redirect_stdout
from dataclasses import asdict, replace
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from palamedes import build_parser
from palamedes_planning_brief import _read_object
from palamedes_sdk import evidence_cli
from palamedes_sdk.modules import Observation, ObservationSet, SourcePolicy, verify_observations
from test_evidence_checks import ALLOWED, FILE, ROW, stored_observation, verified_point
from test_evidence_summary import report_for, saved_generation
from test_expert_prompt import RecordingProvider
from test_observation_set import cite_all, example_set, projected
from test_planning_evidence import local_observation
from test_quant_handoff import cli


class EvidenceVerificationTests(unittest.TestCase):
    def test_single_observation_is_private_until_summary_is_requested(self):
        item = stored_observation(row=True)
        simple = verify_observations(item)
        self.assertEqual(simple, {
            "valid": True, "source_count": 1, "ancestor_count": 1,
            "source_policy_checked": False, "receipt_ids_checked": False,
            "producer_checks_repeated": False, "execution_authority_issued": False,
        })
        policy = SourcePolicy(ALLOWED, required_checks=(("quant", ROW),))
        detailed = verify_observations(item, source_policy=policy, expected_receipt_ids=(item.receipt_id,),
                                       include_evidence_summary=True)
        summary = detailed.pop("evidence_summary")
        self.assertEqual(detailed, dict(simple, source_policy_checked=True, receipt_ids_checked=True))
        self.assertEqual(summary["direct_sources"], [
            dict(domain="quant", version="3", input_checks=[FILE, ROW], required_checks=[ROW]),
        ])
        self.assertFalse(summary["supplied_evidence_checked"])
        self.assertFalse(summary["producer_checks_repeated"])
        for value in (item.receipt_id, *item.observation.values()):
            self.assertNotIn(value, str(summary))
        summary["direct_sources"][0]["input_checks"].clear()
        self.assertEqual(item.receipt["input_checks"], [FILE, ROW])

    def test_reject_valid_substitution_and_malformed_pins(self):
        original = projected("a", "One missing")
        other = projected("a", "Two missing")
        policy = SourcePolicy((("inventory", "1"),))
        self.assertTrue(verify_observations(other, source_policy=policy)["valid"])
        for ids in ((other.receipt_id,), (), [], (original.receipt_id,) * 2, (1,), ("",),
                    original.receipt_id, False, {original.receipt_id}, [" " + original.receipt_id]):
            with self.subTest(ids=ids), self.assertRaisesRegex(ValueError, "receipt"):
                verify_observations(original, source_policy=policy, expected_receipt_ids=ids)

    def test_order_and_shared_ancestors_are_checked_without_planning(self):
        pair = example_set()
        ordered = [item.receipt_id for item in pair.observations]
        report = verify_observations(pair, expected_receipt_ids=ordered)
        self.assertEqual((report["source_count"], report["ancestor_count"]), (2, 1))
        for ids in (ordered[::-1], ordered[:1], ordered + [ordered[0]]):
            with self.assertRaisesRegex(ValueError, "receipt"):
                verify_observations(pair, expected_receipt_ids=ids)
        pair.observations[0].parents[0]["status"] = "rejected"
        with self.assertRaises(ValueError):
            verify_observations(pair, expected_receipt_ids=ordered)

    def test_count_an_ancestor_once_even_when_it_is_also_a_direct_source(self):
        parent = local_observation()
        root = Observation.from_dict(parent.export_observation())
        child = projected("other", "Approved statement", parent)
        for direct in ((root, child), (child, root)):
            batch = ObservationSet(direct)
            report = verify_observations(batch, include_evidence_summary=True)
            self.assertEqual(report["ancestor_count"], 0)
            self.assertEqual(report["evidence_summary"]["ancestor_count"], 0)

    def test_each_direct_producer_has_to_pass_its_own_checks(self):
        parent = verified_point("root", (ROW,), domain="collection")
        first = verified_point("first", (FILE, ROW), parent=parent)
        second = verified_point("second", (FILE,), parent=parent)
        batch = ObservationSet(tuple(Observation.from_dict(item.export_observation(parents=[parent.receipt]))
                                     for item in (first, second)))
        for policy in (SourcePolicy(ALLOWED, required_checks=(("quant", ROW),)),
                       SourcePolicy(ALLOWED, required_domains=("collection",)),
                       SourcePolicy((("quant", "2"),)), True):
            with self.assertRaises(ValueError):
                verify_observations(batch, source_policy=policy)
        self.assertTrue(verify_observations(batch, source_policy=SourcePolicy(
            ALLOWED, required_checks=(("quant", FILE),)))["source_policy_checked"])

    def test_reject_changed_input_and_invalid_shapes(self):
        item = stored_observation(row=True)
        for invalid in (None, item.to_dict(), local_observation(), [], replace(item, parents=()),
                        replace(item, observation=dict(item.observation, statement="changed"))):
            with self.assertRaises(ValueError):
                verify_observations(invalid)
        for invalid in (None, 1, 0, "yes"):
            with self.assertRaises(ValueError):
                verify_observations(item, include_evidence_summary=invalid)

    def test_file_formats_share_validation_and_never_expose_private_output(self):
        pair = example_set()
        a, b = pair.observations
        extra = local_observation()
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for name, data in (("batch", pair.to_dict()), ("a", a.to_dict()), ("b", b.to_dict()),
                               ("local", asdict(extra)), ("extra", extra.export_observation())):
                (root / name).write_text(json.dumps(data), encoding="utf-8")
            before = {p: p.read_bytes() for p in root.iterdir()}
            args = ("evidence-verify", "--evidence-summary", "--expect-receipt-id", a.receipt_id,
                    "--expect-receipt-id", b.receipt_id, "--expect-receipt-id", extra.receipt_id)
            saved = cli(root, *args, "--evidence", "batch", "--evidence", "local")
            split = cli(root, *args, "--evidence", "a", "--evidence", "b", "--evidence", "extra")
            self.assertEqual(saved, split)
            self.assertEqual((saved["source_count"], saved["ancestor_count"]), (3, 0))
            for private in ("private-path", "original-path", a.receipt_id, extra.receipt_id,
                            a.observation["statement"], "inv-1"):
                self.assertNotIn(private, str(saved))
            cli(root, *args, "--evidence", "b", "--evidence", "a", "--evidence", "extra", success=False)
            cli(root, "evidence-verify", "--evidence", "batch", "--evidence", "a", success=False)
            self.assertEqual(before, {p: p.read_bytes() for p in root.iterdir()})

    def test_offline_command_rejects_ambiguous_inputs_and_relaxed_checks(self):
        source = stored_observation(row=False)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "data"
            args = ("evidence-verify", "--evidence", "data")
            path.write_text(json.dumps(source.to_dict()), encoding="utf-8")
            allowed = ("--evidence-from", "quant", "3")
            required = ("--require-evidence-check", "quant", ROW)
            for flags in (required, (*allowed, *required), ("--require-evidence-domain", "quant"),
                          ("--evidence-from", "quant", "2"), ("--expect-receipt-id", "0" * 64),
                          ("--expect-context-binding", "not-supported")):
                cli(folder, *args, *flags, success=False)
            for invalid in ('{"receipt": {}, "receipt": {}}', '[]', '{"a": NaN}', '{',
                            json.dumps(dict(asdict(local_observation()), observation=source.observation))):
                path.write_text(invalid, encoding="utf-8")
                cli(folder, *args, success=False)

    def test_cli_requires_evidence_and_reads_each_source_once(self):
        with TemporaryDirectory() as folder:
            cli(folder, "evidence-verify", success=False)
            paths = [str(Path(folder) / name) for name in ("one", "two")]
            for path, item in zip(paths, example_set().observations):
                Path(path).write_text(json.dumps(item.to_dict()), encoding="utf-8")
            args = build_parser().parse_args(["evidence-verify", "--evidence", paths[0], "--evidence", paths[1]])
            output = StringIO()
            with patch.object(evidence_cli, "read_json_object", wraps=evidence_cli.read_json_object) as calls:
                with redirect_stdout(output):
                    args.func(args)
            self.assertEqual([c.args[0] for c in calls.call_args_list], paths)
            self.assertEqual(json.loads(output.getvalue())["source_count"], 2)

    def test_cli_and_planning_report_the_same_checked_sources(self):
        source = stored_observation(row=True)
        policy = SourcePolicy(ALLOWED, required_checks=(("quant", ROW),))
        saved = saved_generation(source, source_policy=policy)
        summary = report_for(saved, source_policy=policy)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "row"
            path.write_text(json.dumps(source.to_dict()), encoding="utf-8")
            report = cli(folder, "evidence-verify", "--evidence", path, "--evidence-from", "quant", "3",
                         "--evidence-from", "collection", "1", "--require-evidence-check", "quant", ROW,
                         "--expect-receipt-id", source.receipt_id, "--evidence-summary")
        self.assertEqual(report["evidence_summary"], summary)

    def test_trusted_receipt_ids_reach_all_planning_commands(self):
        pair = example_set()
        first, second = pair.observations
        provider = RecordingProvider([])
        cite_all(provider.payloads[-1], pair.checked_observations())
        with TemporaryDirectory() as folder:
            root = Path(folder)
            mission, batch, output = root / "mission", root / "batch", root / "generation"
            preview, receipt = root / "preview", root / "receipt"
            mission.write_text('{"mission":"Check the handoff"}', encoding="utf-8")
            batch.write_text(json.dumps(pair.to_dict()), encoding="utf-8")
            pins = ("--expect-receipt-id", first.receipt_id, "--expect-receipt-id", second.receipt_id)
            evidence = ("--evidence", batch, "--evidence-from", "inventory", "1")
            self.assertTrue(cli(root, "evidence-verify", *evidence, *pins)["receipt_ids_checked"])
            plan = ("--mission", mission, "--planning-stage", "direction", *evidence)
            checked = cli(root, "prompt-preview", *plan, *pins)
            self.assertEqual(checked, cli(root, "prompt-preview", *plan))
            self.assertEqual(checked["parent_ids"], [first.receipt_id, second.receipt_id])
            preview.write_text(json.dumps(checked), encoding="utf-8")
            flags = ("planning-brief", *plan, *pins, "--expect-preview", preview, "--output", output)
            args = build_parser().parse_args(list(map(str, flags)))
            stream = StringIO()
            with patch("palamedes_planning_brief.provider_from_config", return_value=provider), redirect_stdout(stream), \
                    patch("palamedes_planning_brief._read_object", wraps=_read_object) as reads:
                args.func(args)
            self.assertEqual(sum(call.args[0] == str(batch) for call in reads.call_args_list), 1)
            receipt.write_text(stream.getvalue(), encoding="utf-8")
            replay = ("planning-verify", "--mission", mission, "--generation", output, "--receipt", receipt,
                      "--expect-preview", preview, *evidence)
            report = cli(root, *replay, *pins)
            self.assertTrue(report["valid"] and report["evidence_checked"] and report["preview_checked"])
            self.assertEqual(report, cli(root, *replay))
            cli(root, *replay, "--expect-receipt-id", second.receipt_id, "--expect-receipt-id", first.receipt_id,
                success=False)

    def test_replaced_file_stops_before_budget_or_model_setup(self):
        original = projected("same", "One missing")
        substitute = projected("same", "Two missing")
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "evidence"
            mission = root / "mission"
            mission.write_text('{"mission":"Check the report"}', encoding="utf-8")
            source.write_text(json.dumps(original.to_dict()), encoding="utf-8")
            inputs = ("--evidence", source, "--expect-receipt-id", original.receipt_id)
            self.assertTrue(cli(root, "evidence-verify", *inputs)["valid"])
            source.write_text(json.dumps(substitute.to_dict()), encoding="utf-8")
            shared = ("--mission", mission, *inputs)
            parser = build_parser()
            with patch("palamedes_planning_brief.provider_from_config") as provider, \
                    patch("palamedes_planning_brief.open_attempt_budget") as budget:
                for flags in (("prompt-preview", *shared),
                              ("prompt-preview", *shared, "--resume-review", root / "unread"),
                              ("planning-brief", *shared, "--attempt-budget", root / "budget",
                               "--output", root / "unused")):
                    args = parser.parse_args(list(map(str, flags)))
                    with self.assertRaisesRegex(ValueError, "receipt"):
                        args.func(args)
                provider.assert_not_called()
                budget.assert_not_called()
            self.assertEqual(set(root.iterdir()), {mission, source})

    def test_receipt_ids_need_evidence_and_cannot_target_another_module(self):
        with TemporaryDirectory() as folder:
            mission = Path(folder) / "mission"
            mission.write_text('{"mission":"Check input"}', encoding="utf-8")
            pins = ("--expect-receipt-id", "a" * 64)
            error = cli(folder, "prompt-preview", "--mission", mission, *pins, success=False)
            self.assertIn("requires --evidence", error)
            error = cli(folder, "prompt-preview", "--module", "quant", "--request-file", mission, *pins, success=False)
            self.assertIn("planning mission", error)
