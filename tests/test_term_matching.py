"""The shared matcher also runs in an isolated terminology skill."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from palamedes_sdk import term_matching
from palamedes_sdk.expert_domains import COLLECTION, PLANNING, QUANT
from palamedes_sdk.expert_prompt import SelectionContext, expert_prompt
from palamedes_sdk.expert_review import preview_module_prompt
from palamedes_sdk.evidence_modules import collection_module


class StandaloneSelectionTests(unittest.TestCase):
    def test_only_the_matcher_and_standard_library_are_required(self):
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "term_matching.py"
            shutil.copyfile(term_matching.__file__, script)
            proc = subprocess.run(
                [sys.executable, "-I", "-B", "-S", "-c", """
from runpy import run_path
from types import SimpleNamespace
select = run_path("term_matching.py")["select_techniques"]
rows = [SimpleNamespace(domain=d, term=n, cues=c) for d, n, c in [
    ("archive", "Snapshot", "original copy"),
    ("archive", "Length", "byte count"),
    ("forecast", "Error", "loss"),
    ("plan", "Cost", "cost"),
]]
assert select("original copy, byte count, loss, cost", iter(rows)) == [rows[0], rows[2], rows[3]]
assert select("원문 그대로 전달만 해줘", iter(rows), field_match=lambda row: True) == []
assert select("Keep the Snapshot and Length. Review cost.", rows) == [rows[3]]
assert select("비용은 그대로. ＬＯＳＳ를 검토해", rows) == [rows[2]]
"""],
                check=True, capture_output=True, cwd=directory, timeout=10,
            )
            self.assertEqual((proc.stdout, proc.stderr), (b"", b""))
            self.assertEqual(list(Path(directory).iterdir()), [script])

    def test_skip_does_not_enumerate_candidates(self):
        def source():
            self.fail("selection is disabled")
            yield

        for text in ("", "용어 추가 없이 작성해", "What does checksum mean?", "Stop here."):
            self.assertEqual(term_matching.select_techniques(text, source()), [])


class ActionCueTests(unittest.TestCase):
    def terms(self, text, **kwargs):
        advice = expert_prompt(text, "planning", PLANNING + QUANT + COLLECTION,
                               supporting_domains=("quant", "collection"), **kwargs)
        return [item["term"] for item in advice.get("techniques", [])]

    def test_actions_inside_cues_start_new_work_after_an_exclusion(self):
        for action, name in (
            ("verify the checksum", "Fixity Check"),
            ("deduplicate rows", "Deduplication"),
            ("compare alternatives", "Decision Analysis"),
            ("compare the alternatives", "Decision Analysis"),
            ("test whether the assumption holds", "Validation Probe"),
        ):
            for prefix in ("Skip scenario probabilities and ", "Show the Brier Score and ",
                           "Preserve the backtest, "):
                with self.subTest(prefix=prefix, action=action):
                    self.assertEqual(self.terms(prefix + action), [name])

    def test_explicit_negation_applies_to_the_verb_in_a_cue(self):
        for action in ("verify the checksum", "compare alternatives", "test whether demand exists",
                       "deduplicate rows", "compare the alternatives"):
            for prefix in ("Do not ", "Don't ", "Never ", "Do not review Brier Score or "):
                with self.subTest(prefix=prefix, action=action):
                    self.assertEqual(self.terms(prefix + action), [])
        self.assertEqual(self.terms("Do not verify the checksum or deduplicate rows. Review Brier Score."),
                         ["Brier Score"])
        self.assertEqual(self.terms("Don't verify the checksum here. Verify the checksum again."),
                         ["Fixity Check"])
        self.assertEqual(self.terms("Keep file integrity and duplicate records."), [])

    def test_a_negative_constraint_still_vetoes_a_positive_request(self):
        context = SelectionContext(constraints=("Do not verify the checksum.",))
        self.assertEqual(self.terms("Check file integrity and Brier Score.", selection=context), ["Brier Score"])

    def test_collection_review_budget_follows_the_action(self):
        module = collection_module(self.fail)
        skip = preview_module_prompt(module, "Don't verify the checksum.", depth=4, max_calls=0)
        self.assertEqual(skip["calls"]["with_repair"], 0)
        active = preview_module_prompt(module, "Skip the forecast and verify the checksum.", depth=4)
        self.assertEqual(active["calls"]["minimum"], 6)
        self.assertEqual(active["guidance"]["techniques"][0]["term"], "Fixity Check")
