"""Exercise the package check without importing the fixture modules."""

import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from scripts.check_package import LEDGER, ledger_files, module_errors, wheel_errors


class PackageContractTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.files = {}

    def source(self, name, text="", *, declared=True):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if declared:
            self.files[name] = path

    def test_reports_lazy_and_transitive_imports_without_running_the_code(self):
        self.source("palamedes.py", "def start():\n    from palamedes_app import run\n")
        self.source("palamedes_app.py", "import json, palamedes_logic as logic\n", declared=False)
        self.source("palamedes_logic.py", "import palamedes_app\nraise AssertionError\n", declared=False)
        self.source("palamedes_scratch.py", "invalid Python", declared=False)
        self.assertEqual(module_errors(self.root, self.files), [
            "palamedes:2 imports undeclared palamedes_app",
            "palamedes_app:1 imports undeclared palamedes_logic",
            "palamedes_logic:1 imports undeclared palamedes_app",
        ])
        for name in ("palamedes_app.py", "palamedes_logic.py"):
            self.files[name] = self.root / name
        self.assertEqual(module_errors(self.root, self.files), [])

    def test_checks_relative_imports_and_declared_but_missing_sources(self):
        self.source("palamedes_sdk/__init__.py", "from .client import Client")
        self.source("palamedes_sdk/client.py", "from .adapter import use\nfrom pathlib import Path")
        self.files["palamedes_entry.py"] = self.root / "missing.py"
        self.assertEqual(module_errors(self.root, self.files), [
            "Missing source file for palamedes_entry",
            "palamedes_sdk.client:1 imports undeclared palamedes_sdk.adapter",
        ])

    def test_ledger_keeps_only_declared_helpers(self):
        lock = LEDGER.with_name("_filelock.py")
        self.source(LEDGER, "import fcntl\n")
        self.source(lock, "raise AssertionError('build must not import this')\n")
        self.source(LEDGER.with_name("unused.py"), "raise AssertionError\n")
        expected = {"palamedes_sdk/_team_cognition.py": self.root.resolve() / LEDGER}
        self.assertEqual(ledger_files(self.root), expected)

        self.source(LEDGER, "from ._filelock import exclusive_lock\n")
        expected["palamedes_sdk/_filelock.py"] = self.root.resolve() / lock
        self.assertEqual(ledger_files(self.root), expected)
        self.assertEqual(module_errors(self.root, expected), [])
        self.source(LEDGER, "from .unused import helper\n")
        self.assertEqual(module_errors(self.root, ledger_files(self.root)), [
            "palamedes_sdk._team_cognition:1 imports undeclared palamedes_sdk.unused",
        ])

    def test_ledger_requires_regular_sources(self):
        with self.assertRaisesRegex(ValueError, "team_cognition.py"):
            ledger_files(self.root)
        self.source(LEDGER, "from ._filelock import exclusive_lock\n")
        lock = self.root / LEDGER.with_name("_filelock.py")
        with self.assertRaisesRegex(ValueError, "_filelock.py"):
            ledger_files(self.root)
        lock.mkdir()
        with self.assertRaisesRegex(ValueError, "_filelock.py"):
            ledger_files(self.root)

    def test_ledger_rejects_reserved_package_names(self):
        self.source(LEDGER, "from ._filelock import exclusive_lock\n")
        self.source(LEDGER.with_name("_filelock.py"))
        for name in ("_team_cognition.py", "_filelock.py", "_filelock/__init__.py"):
            with self.subTest(name=name):
                path = self.root / "palamedes_sdk" / name
                self.source(path)
                with self.assertRaisesRegex(ValueError, "Reserved wheel path"):
                    ledger_files(self.root)
                path.unlink()

    def test_reject_missing_unexpected_or_changed_files_in_an_archive(self):
        self.source("palamedes.py", "import palamedes_sdk")
        self.source("palamedes_sdk/__init__.py")
        wheel = self.root / "local.whl"
        with ZipFile(wheel, "w") as archive:
            archive.writestr("palamedes.py", "import os")
            archive.writestr("local.py", "")
        self.assertEqual(wheel_errors(wheel, self.files), [
            "Missing from wheel: palamedes_sdk/__init__.py",
            "Unexpected Python file in wheel: local.py",
            "Wheel differs from source: palamedes.py",
        ])
        with ZipFile(wheel, "w") as archive:
            for name, path in self.files.items():
                archive.write(path, name)
            archive.writestr("palamedes.dist-info/METADATA", "Name: palamedes")
        self.assertEqual(wheel_errors(wheel, self.files), [])
