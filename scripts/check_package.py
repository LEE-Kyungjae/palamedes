#!/usr/bin/env python3
"""Check first-party imports against the core manifest and optionally a built wheel."""

from __future__ import annotations

import argparse
import ast
from importlib.util import resolve_name
from pathlib import Path
from zipfile import BadZipFile, ZipFile


ROOT = Path(__file__).resolve().parents[1]
LEDGER = Path("scaffolds/palamedes_agents/src/palamedes_agents/team_cognition.py")


def project_files(root: Path) -> dict[str, Path]:
    try:
        import tomllib
    except ModuleNotFoundError:
        try:
            import tomli as tomllib
        except ModuleNotFoundError as exc:
            raise ValueError("Use Python 3.11+ or install tomli for this development check") from exc

    config = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    try:
        names = config["tool"]["setuptools"]["py-modules"]
    except (KeyError, TypeError) as exc:
        raise ValueError("Missing tool.setuptools.py-modules in pyproject.toml") from exc
    if (not isinstance(names, list) or not names or not all(isinstance(n, str) and n.isidentifier() for n in names)
            or len(set(names)) != len(names)):
        raise ValueError("Expected distinct top-level Python module names")
    files = {f"{name}.py": root / f"{name}.py" for name in names}
    for package in ("palamedes_sdk", "palamedes_mission"):
        if not (root / package / "__init__.py").is_file():
            raise ValueError(f"Missing package {package}")
        for path in (root / package).rglob("*.py"):
            files[path.relative_to(root).as_posix()] = path
    files.update(ledger_files(root))
    return files


def imports(path: Path, module: str):
    """Include lazy imports without running any application or host code."""
    tree = ast.parse(path.read_bytes(), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for entry in node.names:
                yield node.lineno, entry.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            package = module if path.name == "__init__.py" else module.rpartition(".")[0]
            yield node.lineno, resolve_name("." * node.level + node.module, package)


def ledger_files(root: Path) -> dict[str, Path]:
    """Map the standalone ledger and its explicit dependencies into the SDK."""
    root = root.resolve()
    ledger = root / LEDGER
    if not ledger.is_file() or ledger.resolve() != ledger:
        raise ValueError(f"Missing or invalid ledger source: {LEDGER}")

    files = {"palamedes_sdk/_team_cognition.py": ledger}
    # Older ledgers use fcntl directly. A stray sibling must not enter a wheel.
    if any(name == "palamedes_sdk._filelock" for _, name in imports(ledger, "palamedes_sdk._team_cognition")):
        lock = ledger.with_name("_filelock.py")
        if not lock.is_file() or lock.resolve() != lock:
            raise ValueError(f"Missing or invalid ledger source: {lock.relative_to(root)}")
        files["palamedes_sdk/_filelock.py"] = lock
    for name in files:
        target = root / name
        if target.exists() or target.with_suffix("").is_dir():
            raise ValueError(f"Reserved wheel path {name}")
    return files


def module_errors(root: Path, files: dict[str, Path]) -> list[str]:
    modules = {name.removesuffix(".py").removesuffix("/__init__").replace("/", "."): path
               for name, path in files.items()}
    pending = dict(modules)
    checked, errors = set(), []
    while pending:
        module, path = pending.popitem()
        checked.add(module)
        if not path.is_file():
            errors.append(f"Missing source file for {module}")
            continue
        for line, name in imports(path, module):
            if name != "palamedes" and not name.startswith("palamedes_"):
                continue
            if name == "palamedes_agents.team_cognition" or name in modules:
                continue
            errors.append(f"{module}:{line} imports undeclared {name}")
            # Report the full chain in one pass. Never auto-package a local file.
            dependency = root / f"{name}.py"
            if "." not in name and name not in checked and dependency.is_file():
                pending[name] = dependency
    return sorted(errors)


def contract_files(root: Path) -> dict[str, Path]:
    root = root.resolve()
    inventory = (root / "scripts/core_contracts.txt").read_text(encoding="utf-8").splitlines()
    if not inventory or len(set(inventory)) != len(inventory):
        raise ValueError("Expected distinct entries in the core contract inventory")
    files = {}
    for name in inventory:
        source = root / name
        if (not name or Path(name).is_absolute() or ".." in Path(name).parts or Path(name).as_posix() != name
                or not source.is_file() or source.resolve() != source):
            raise ValueError(f"Invalid core contract path: {name}")
        files[f"palamedes_sdk/_contracts/{name}"] = source
    return files


def wheel_errors(wheel: Path, files: dict[str, Path]) -> list[str]:
    errors = []
    with ZipFile(wheel) as archive:
        sources = [name for name in archive.namelist() if not name.endswith("/") and
                   (name.endswith(".py") or not name.partition("/")[0].endswith(".dist-info"))]
        names = set(sources)
        if len(names) != len(sources):
            errors.append("Duplicate files in wheel")
        for name in sorted(files.keys() - names):
            errors.append(f"Missing from wheel: {name}")
        for name in sorted(names - files.keys()):
            kind = "Python file" if name.endswith(".py") else "data file"
            errors.append(f"Unexpected {kind} in wheel: {name}")
        for name in sorted(files.keys() & names):
            if archive.read(name) != files[name].read_bytes():
                errors.append(f"Wheel differs from source: {name}")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", type=Path, help="Compare installed Python and contract files with the source tree.")
    args = parser.parse_args()
    try:
        files = project_files(ROOT)
        errors = module_errors(ROOT, files)
        contracts = contract_files(ROOT)
        if args.wheel and not errors:
            errors.extend(wheel_errors(args.wheel, {**files, **contracts}))
    except (OSError, SyntaxError, ImportError, BadZipFile, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    if errors:
        raise SystemExit("\n".join(errors))
    print(f"Checked first-party imports for {len(files)} Python files")
    print(f"Checked {len(contracts)} core contract files")
    if args.wheel:
        print(f"Wheel matches source: {args.wheel.name}")


if __name__ == "__main__":
    main()
