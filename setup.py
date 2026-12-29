#!/usr/bin/env python3
"""Use the project metadata and module manifest from pyproject.toml."""

from pathlib import Path
from runpy import run_path

from setuptools import setup
from setuptools.command.build_py import build_py


# Use the same inventory and validation for wheel, sdist and package-check.
# Loading by path keeps isolated builds independent of an installed Palamedes.
CHECKER = "scripts/check_package.py"
CONTRACTS = run_path(CHECKER)["contract_files"](Path.cwd())


class BuildCore(build_py):
    """Ship the shared ledger and only the contracts needed by the installed core."""

    def find_package_modules(self, package, package_dir):
        modules = super().find_package_modules(package, package_dir)
        if package == "palamedes_sdk":
            source = "scaffolds/palamedes_agents/src/palamedes_agents/team_cognition.py"
            modules.append((package, "_team_cognition", source))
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
