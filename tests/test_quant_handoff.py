"""Offline exchange between a host-private Quant sample and shareable observations."""

from copy import deepcopy
from dataclasses import asdict
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from palamedes_observe import fingerprint
from palamedes_sdk.local_files import read_json_object, write_new_json
from palamedes_sdk.modules import ObservationSet
from palamedes_sdk.quant_research import quant_comparison_input, read_quant_input
import test_quant_research as fixtures


CLI = Path(__file__).resolve().parents[1] / "palamedes.py"


def cli(folder, *args, success=True):
    response = subprocess.run([sys.executable, "-B", str(CLI), *args], cwd=folder,
                              capture_output=True, text=True, timeout=20)
    for private in ("Traceback", "private-path", "private-token"):
        if private in response.stdout or private in response.stderr:
            raise AssertionError("Private details in command output")
    if success:
        if response.returncode:
            raise AssertionError(response.stderr)
        return json.loads(response.stdout)
    if not response.returncode or response.stdout:
        raise AssertionError("Expected a clean CLI rejection")
    return response.stderr


def inventory():
    host = fixtures.QuantResearchTests()
    host.setUp()
    return host


def request(host, day=3):
    query = dict(host.query, cutoff=fixtures.day(day))
    return quant_comparison_input(iter([host.late, host.latest, host.base]), **query)


def _resave(sample):
    saved = sample["evidence"]
    saved["receipt"]["parent_id"] = fingerprint(sample["collection_receipt"])
    saved["receipt"]["output_id"] = fingerprint(saved["output"])
    saved["receipt_id"] = fingerprint(saved["receipt"])


class QuantHandoffTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.host = inventory()
        self.source = self.folder / "private.json"
        self.report = self.folder / "report.json"
        self.pair = self.folder / "share" / "observations.json"
        self.packet = request(self.host)
        write_new_json(self.source, self.packet)
        self.compare = ["quant-compare", "--input", self.source, "--output", self.report]
        self.verify = ["quant-verify", "--input", self.source, "--report", self.report]

    def test_packet_is_scoped_to_the_cutoff_and_replays_the_same_receipt(self):
        host = self.host
        initial = self.source.read_bytes()
        self.assertIn(b"private-path", initial)
        self.assertNotIn(host.late.point["evidence_id"].encode(), initial)
        self.assertEqual(self.packet, quant_comparison_input([host.base, host.latest], **host.query))
        samples, query = read_quant_input(read_json_object(self.source))
        self.assertEqual(len(samples), 2)
        self.assertEqual(query, host.query)
        expected = host.compare(host.base, host.latest)
        self.assertEqual(cli(self.folder, *self.compare), expected.output)
        self.assertEqual(read_json_object(self.report), asdict(expected))
        self.assertEqual(expected.receipt["input_id"], self.packet["input_id"])
        self.assertNotIn("private-path", self.report.read_text(encoding="utf-8"))
        reply = cli(self.folder, *self.verify)
        self.assertTrue(reply["valid"])
        self.assertFalse(reply["execution_authority_issued"] or reply["evidence_exported"] or self.pair.exists())
        self.assertEqual(reply["receipt_id"], expected.receipt_id)
        self.assertTrue(cli(self.folder, *self.verify, "--export-evidence", self.pair)["evidence_exported"])
        self.assertTrue(cli(self.folder, *self.verify, "--evidence", self.pair)["evidence_checked"])
        packet = read_json_object(self.pair)
        self.assertEqual(ObservationSet.from_dict(packet).checked_observations("quant"),
                         [host.base.evidence.checked_observation(), host.latest.evidence.checked_observation()])
        for field in ("private-path", "transformation_lineage", "difference", "storage_uri", "license_policy"):
            self.assertNotIn(field, json.dumps(packet))
        self.assertEqual(initial, self.source.read_bytes())

    def test_replay_rejects_changed_input_result_and_even_a_valid_different_pair(self):
        cli(self.folder, *self.compare)
        cli(self.folder, *self.verify, "--export-evidence", self.pair)
        original = self.source.read_bytes()
        later = request(self.host, day=4)
        self.source.write_text(json.dumps(later), encoding="utf-8")
        cli(self.folder, *self.verify, "--export-evidence", "unexpected", success=False)
        self.assertFalse((self.folder / "unexpected").exists())
        updated = self.folder / "later.json"
        self.assertEqual(cli(self.folder, *self.compare[:-1], updated)["difference"], "-15")
        cli(self.folder, *self.verify[:-1], updated, "--evidence", self.pair, success=False)
        self.source.write_bytes(original)
        saved = read_json_object(self.report)
        saved["output"]["difference"] = "-15"
        saved["receipt"]["output_id"] = fingerprint(saved["output"])
        saved["receipt_id"] = fingerprint(saved["receipt"])
        self.report.write_text(json.dumps(saved), encoding="utf-8")
        cli(self.folder, *self.verify, "--export-evidence", "unexpected", success=False)
        self.assertFalse((self.folder / "unexpected").exists())

    def test_no_extra_receipt_fields_or_local_only_observations(self):
        for kind in ("note", "labels", "annotation", "entitlement"):
            with self.subTest(kind=kind):
                packet = deepcopy(self.packet)
                sample = packet["inputs"]["samples"][0]
                if kind == "entitlement":
                    sample["evidence"]["output"]["license_policy"] = "entitlement:private-token"
                elif kind == "labels":
                    sample["evidence"]["receipt"]["terms"] = [{"data": "private-token"}]
                elif kind == "annotation":
                    sample["collection_receipt"]["observation_id"] = "private-token"
                else:
                    sample["collection_receipt"]["note"] = "private-token"
                _resave(sample)
                packet["input_id"] = fingerprint(packet["inputs"])
                self.source.write_text(json.dumps(packet), encoding="utf-8")
                with self.assertRaises(PermissionError if kind == "entitlement" else ValueError):
                    read_quant_input(packet)
                cli(self.folder, *self.compare, success=False)
                self.assertFalse(self.report.exists())

    def test_shape_duplicate_future_and_disguised_edits_fail(self):
        for kind in ("duplicate", "future", "extra", "missing", "value", "mislabeled", "corrupt", "mixed"):
            with self.subTest(kind=kind):
                packet = deepcopy(self.packet)
                samples = packet["inputs"]["samples"]
                if kind == "duplicate":
                    samples.append(samples[0])
                elif kind == "future":
                    samples.append(asdict(self.host.late))
                elif kind == "extra":
                    samples[0]["row"] = "private-token"
                elif kind == "missing":
                    del samples[0]["recorded_at"]
                elif kind == "value":
                    samples[0]["point"]["value"] = 999
                elif kind == "mislabeled":
                    packet["inputs"]["metric"] = "other"
                elif kind == "mixed":
                    samples[0]["collection_receipt"] = samples[1]["collection_receipt"]
                packet["input_id"] = fingerprint(packet["inputs"])
                if kind == "corrupt":
                    packet["inputs"]["cutoff"] = fixtures.day(5)
                with self.assertRaises(ValueError):
                    read_quant_input(packet)

    def test_exclusive_publication_and_invalid_json_preserve_files(self):
        cli(self.folder, *self.compare)
        saved = self.report.read_bytes()
        self.assertIn("exists", cli(self.folder, *self.compare, success=False))
        self.assertEqual(self.report.read_bytes(), saved)
        link = self.folder / "link.json"
        try:
            link.symlink_to(self.pair)
        except (NotImplementedError, OSError):
            pass
        else:
            cli(self.folder, *self.verify, "--export-evidence", link, success=False)
            self.assertTrue(link.is_symlink())
            self.assertFalse(self.pair.exists())
        files = set(self.folder.iterdir())
        with self.assertRaises(ValueError):
            write_new_json(self.folder / "bad.json", {"value": float("nan")})
        self.assertEqual(set(self.folder.iterdir()), files)
        for malformed in ('{"outer":{"a":0,"a":1}}', '{"x": 1e309}', '{"x": NaN}', '{"x":"\\udfff"}', '[]'):
            self.source.write_text(malformed, encoding="utf-8")
            with self.assertRaises(ValueError):
                read_json_object(self.source)
        self.assertEqual(self.report.read_bytes(), saved)
