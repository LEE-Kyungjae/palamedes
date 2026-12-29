#!/usr/bin/env python3
"""Use the project metadata and module manifest from pyproject.toml."""

from setuptools import setup
from setuptools.command.build_py import build_py


class BuildCore(build_py):
    """Ship the shared ledger without claiming the separate palamedes-agents package."""

    def find_package_modules(self, package, package_dir):
        modules = super().find_package_modules(package, package_dir)
        if package == "palamedes_sdk":
            source = "scaffolds/palamedes_agents/src/palamedes_agents/team_cognition.py"
            modules.append((package, "_team_cognition", source))
        return modules


setup(cmdclass={"build_py": BuildCore})
