"""Local files shared by module hosts. Never replace an existing artifact."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def read_json_object(filename) -> dict:
    """Reject ambiguous or non-portable input before comparing module fingerprints."""
    path = Path(filename).expanduser()
    try:
        value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
        # Reject unpaired surrogates, non-finite literals and floats that overflowed when parsed.
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {path} at line {exc.lineno}, column {exc.colno}") from exc
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError(f"Cannot read JSON file {path}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    return value


def _publish_new(path, write, kind, *, newline=None):
    """Publish a complete private file exclusively, even if another writer finishes first."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                                newline=newline, delete=False)
        try:
            with temporary:
                write(temporary)
            os.link(temporary.name, path)
        finally:
            Path(temporary.name).unlink(missing_ok=True)
    except FileExistsError as exc:
        raise ValueError(f"output already exists: {path}") from exc
    except (OSError, RecursionError) as exc:
        raise ValueError(f"Cannot write {kind} file {path}") from exc


def write_new_json(path: Path, result: dict) -> None:
    def write(stream):
        json.dump(result, stream, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")

    _publish_new(path, write, "JSON")


def write_new_text(path: Path, text: str) -> None:
    """Preserve the caller's exact line endings across platforms."""
    _publish_new(path, lambda stream: stream.write(text), "text", newline="")
