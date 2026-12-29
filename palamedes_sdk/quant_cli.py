"""Offline commands for a trusted host's fixed comparison input."""

from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path

from .local_files import read_json_object, write_new_json


def add_quant_commands(sub):
    compare = sub.add_parser("quant-compare", help="Compare two verified measurements offline.")
    compare.add_argument("--input", required=True, help="Host-private Quant input for this cutoff.")
    compare.add_argument("--output", required=True, help="New comparison file with its receipt.")
    compare.set_defaults(func=_compare)

    verify = sub.add_parser("quant-verify", help="Replay a saved comparison against the original input.")
    verify.add_argument("--input", required=True, help="Original host-private Quant input.")
    verify.add_argument("--report", required=True, help="Comparison and receipt from quant-compare.")
    evidence = verify.add_mutually_exclusive_group()
    evidence.add_argument("--export-evidence", help="Write approved source claims to a new Planning evidence file.")
    evidence.add_argument("--evidence", help="Check a previously exported pair of observations.")
    verify.set_defaults(func=_verify_report)


def _load(path):
    from .quant_research import read_quant_input

    try:
        return read_quant_input(read_json_object(path))
    except PermissionError as exc:
        raise ValueError("Local-only evidence cannot be used in this comparison") from exc


def _compare(args):
    from .quant_research import compare_quant_observations

    samples, query = _load(args.input)
    # The complete outcome, including its receipt, is published in one file.
    result = compare_quant_observations(samples, record=lambda _: None, **query)
    write_new_json(Path(args.output).expanduser(), asdict(result))
    print(json.dumps(result.output, ensure_ascii=False, indent=2, sort_keys=True))


def _verify_report(args):
    from palamedes_observe import fingerprint

    from .modules import ObservationSet, Outcome
    from .quant_research import comparison_observations, verify_quant_comparison

    samples, query = _load(args.input)
    saved = read_json_object(args.report)
    if set(saved) != {"output", "receipt", "receipt_id"}:
        raise ValueError("Expected the saved comparison and its receipt")
    result = Outcome(**saved)
    if args.export_evidence is not None or args.evidence is not None:
        # comparison_observations replays the calculation before projecting either claim.
        pair = comparison_observations(result, samples, **query).to_dict()
        if args.evidence is not None:
            original = ObservationSet.from_dict(read_json_object(args.evidence))
            if fingerprint(original.to_dict()) != fingerprint(pair):
                raise ValueError("Evidence differs from the selected observations")
        else:
            write_new_json(Path(args.export_evidence).expanduser(), pair)
    else:
        verify_quant_comparison(result, samples, **query)
    print(json.dumps({
        "valid": True, "receipt_id": result.receipt_id, "execution_authority_issued": False,
        "evidence_checked": args.evidence is not None, "evidence_exported": args.export_evidence is not None,
    }, sort_keys=True))
