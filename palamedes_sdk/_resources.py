"""Resolve read-only core contracts independently of the selected workspace."""

from importlib.resources import files
from pathlib import Path


_SOURCE = Path(__file__).resolve().parents[1]
_BUNDLED = files("palamedes_sdk").joinpath("_contracts")
# A checkout has the build inventory. Never fall back to unrelated top-level
# schemas, spec or tests directories in an installation.
IN_CHECKOUT = not _BUNDLED.is_dir() and (_SOURCE / "scripts" / "core_contracts.txt").is_file()
CONTRACT_ROOT = _SOURCE if IN_CHECKOUT else _BUNDLED
