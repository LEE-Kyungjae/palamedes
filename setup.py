#!/usr/bin/env python3
"""Use the project metadata and module manifest from pyproject.toml."""

from pathlib import Path
from runpy import run_path

from setuptools import setup
from setuptools.command.build_py import build_py


# Use the same inventory and validation for wheel, sdist and package-check.
# Loading by path keeps isolated builds independent of an installed Palamedes.
CHECKER = "scripts/check_package.py"
inventory = run_path(CHECKER)
CONTRACTS = inventory["contract_files"](Path.cwd())
LEDGER_FILES = inventory["ledger_files"](Path.cwd())


class BuildCore(build_py):
    """Ship the shared ledger and only the contracts needed by the installed core."""

    def find_package_modules(self, package, package_dir):
        modules = super().find_package_modules(package, package_dir)
        if package == "palamedes_sdk":
            for name, source in LEDGER_FILES.items():
                modules.append((package, Path(name).stem, str(source.relative_to(Path.cwd()))))
        return modules

    def get_source_files(self):
        # A source distribution must be able to build the same wheel offline.
        sources = [str(path.relative_to(Path.cwd())) for path in CONTRACTS.values()]
        return [*super().get_source_files(), CHECKER, "scripts/core_contracts.txt", *sources]

    def build_package_data(self):
        super().build_package_data()
        for name, source in CONTRACTS.items():
            target = Path(self.build_lib) / name
            self.mkpath(str(target.parent))
            self.copy_file(str(source), str(target))


setup(cmdclass={"build_py": BuildCore})
