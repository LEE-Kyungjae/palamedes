"""Export the exact technique definitions a host can pass to a standalone selector."""

from __future__ import annotations

from collections import Counter
import csv
from dataclasses import asdict
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path

from .local_files import write_new_text


def read_catalogs(files):
    """Keep files separate until the host has selected its allowed domains."""
    from .expert_prompt import load_techniques

    rows = []
    for filename in files if isinstance(files, (list, tuple)) else [files]:
        try:
            with Path(filename).expanduser().open(encoding="utf-8-sig", newline="") as stream:
                rows.extend(load_techniques(stream))
        except (OSError, ValueError) as exc:
            raise ValueError(f"Invalid expert catalog {filename}: {exc}") from exc
    return tuple(rows)


def export_catalog(path: Path, *, domains=(), catalog=()) -> dict:
    """Merge in prompt order, round-trip through the reader, then publish once."""
    from .expert_domains import BUILTIN_TECHNIQUES, domain_techniques
    from .expert_prompt import Technique, load_techniques

    if not isinstance(domains, (list, tuple)) or not all(isinstance(d, str) and d.strip() for d in domains):
        raise ValueError("Expected a sequence of domain names")
    extra = tuple(catalog)
    if not all(isinstance(row, Technique) for row in extra):
        raise ValueError("Expected technique definitions")
    available = {row.domain for row in (*BUILTIN_TECHNIQUES, *extra)}
    if set(domains) - available:
        raise ValueError("Unknown module domain")
    selected = domains or sorted(available)
    rows = domain_techniques(selected[0], selected[1:], extra)
    stream = StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=list(Technique.__annotations__), delimiter="\t")
    writer.writeheader()
    writer.writerows(asdict(row) for row in rows)
    text = stream.getvalue()
    stream.seek(0)
    if load_techniques(stream) != rows:
        raise ValueError("Technique definitions changed during export")
    digest = sha256(text.encode("utf-8")).hexdigest()
    write_new_text(path, text)
    return {"domains": dict(Counter(row.domain for row in rows)), "techniques": len(rows), "sha256": digest}


def add_catalog_command(sub):
    parser = sub.add_parser("expert-catalog", help="Export built-in and trusted techniques as a UTF-8 TSV.")
    parser.add_argument("--expert-catalog", action="append", default=[], help="Add a trusted TSV. Repeat for more.")
    parser.add_argument("--domain", action="append", default=[], help="Include only these domains. Repeat for more.")
    parser.add_argument("--output", required=True, help="New table path. Existing files are preserved.")
    parser.set_defaults(func=_export)


def _export(args):
    result = export_catalog(Path(args.output).expanduser(), domains=args.domain,
                            catalog=read_catalogs(args.expert_catalog))
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
