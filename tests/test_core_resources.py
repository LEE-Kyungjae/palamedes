"""Core contracts must travel with Palamedes and stay independent of plan state."""

from argparse import Namespace
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import palamedes
import palamedes_conformance
import palamedes_host_contract
from scripts.check_package import contract_files, wheel_errors


ROOT = Path(__file__).resolve().parents[1]


class CoreResourceTests(unittest.TestCase):
    def test_contract_inventory_includes_every_catalog_path_and_case(self):
        with TemporaryDirectory() as workspace, patch.object(palamedes, "ROOT", Path(workspace)):
            catalog = palamedes.contracts_catalog()
        manifest = palamedes_conformance.load_manifest()
        self.assertEqual(manifest, palamedes.load_contracts_manifest())
        self.assertEqual(str(palamedes_host_contract.HOST_ACTION_CONTRACT_PATH),
                         catalog["contracts"]["host_action_contract"]["path"])
        required = {Path(catalog[key]) for key in ("spec_entrypoint", "stability_policy_path", "versioning_policy_path")}
        required.update(Path(item["path"]) for item in catalog["contracts"].values())
        required.update(palamedes_conformance.CONTRACTS_DIR / item["file"] for item in manifest["cases"])
        required.update((palamedes.schema_path(), ROOT / "spec/conformance.md"))
        self.assertEqual(set(contract_files(ROOT).values()), required)

    def test_invalid_inventory_cannot_copy_a_missing_or_external_file(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            root = base / "project"
            (root / "scripts").mkdir(parents=True)
            inventory = root / "scripts/core_contracts.txt"
            outside = base / "host.json"
            outside.write_text("{}", encoding="utf-8")
            (root / "inside.json").write_text("{}", encoding="utf-8")
            for data in ("", "missing.json", str(outside), "../host.json", "./inside.json", "inside.json\ninside.json"):
                with self.subTest(data=data), self.assertRaises(ValueError):
                    inventory.write_text(data, encoding="utf-8")
                    contract_files(root)
            try:
                (root / "link.json").symlink_to(outside)
            except OSError:
                self.skipTest("Symlink creation is unavailable")
            inventory.write_text("link.json", encoding="utf-8")
            with self.assertRaises(ValueError):
                contract_files(root)

    def test_wheel_check_compares_contract_bytes_and_rejects_unlisted_payloads(self):
        with TemporaryDirectory() as folder:
            wheel = Path(folder) / "local.whl"
            files = contract_files(ROOT)
            changed, missing, duplicate = list(files)[:3]
            with ZipFile(wheel, "w") as archive:
                for name, path in files.items():
                    archive.write(path, name)
                archive.writestr("palamedes.dist-info/METADATA", "Name: palamedes")
            self.assertEqual(wheel_errors(wheel, files), [])
            with ZipFile(wheel, "w") as archive:
                for name, path in files.items():
                    if name != missing:
                        archive.writestr(name, b"changed" if name == changed else path.read_bytes())
                with self.assertWarns(UserWarning):
                    archive.write(files[duplicate], duplicate)
                archive.writestr("palamedes_sdk/_contracts/private.json", "{}")
            self.assertCountEqual(wheel_errors(wheel, files), [
                "Duplicate files in wheel", f"Missing from wheel: {missing}",
                f"Wheel differs from source: {changed}",
                "Unexpected data file in wheel: palamedes_sdk/_contracts/private.json",
            ])

    def test_installed_schema_cannot_be_overwritten_by_the_source_maintenance_command(self):
        with patch.object(palamedes, "IN_CHECKOUT", False), patch("pathlib.Path.write_text") as write:
            with self.assertRaisesRegex(ValueError, "source checkout"):
                palamedes.cmd_schema(Namespace(check=False, write=True))
            write.assert_not_called()

    def test_contracts_resolve_inside_a_zip_even_with_unrelated_files_in_the_workspace(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            wheel = base / "local.whl"
            with ZipFile(wheel, "w") as archive:
                for name, path in contract_files(ROOT).items():
                    archive.write(path, name)
                    shadow = base / path.relative_to(ROOT)
                    shadow.parent.mkdir(parents=True, exist_ok=True)
                    shadow.write_text("unrelated", encoding="utf-8")
                for name in ("palamedes_sdk/__init__.py", "palamedes_sdk/client.py", "palamedes_sdk/_resources.py",
                             "palamedes_client.py", "palamedes_host_contract.py"):
                    archive.write(ROOT / name, name)
            code = """
import json, sys
sys.path.insert(0, sys.argv[1])
from palamedes_sdk._resources import CONTRACT_ROOT, IN_CHECKOUT
from palamedes_host_contract import host_action_contract
schema = json.loads((CONTRACT_ROOT / 'schemas' / 'plan.schema.json').read_text(encoding='utf-8'))
print(json.dumps([IN_CHECKOUT, host_action_contract()['role'], schema]))
"""
            result = subprocess.check_output([sys.executable, "-I", "-B", "-c", code, str(wheel)], cwd=base, text=True)
            self.assertEqual(json.loads(result), [False, "planner", palamedes.build_plan_schema()])
