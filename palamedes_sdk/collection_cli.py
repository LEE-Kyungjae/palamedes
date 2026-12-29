"""Offline verification of a trusted host's storage reconciliation snapshot."""

import json
from pathlib import Path

from .local_files import read_json_object, write_new_json


def add_collection_commands(sub):
    verify = sub.add_parser("storage-verify", help="Check DataGround reconciliation counts at a cutoff.")
    verify.add_argument("--input", required=True, help="Private snapshot from the collection host.")
    verify.add_argument("--cutoff", required=True, help="Latest permitted check time with time zone.")
    evidence = verify.add_mutually_exclusive_group()
    evidence.add_argument("--export-evidence", help="Write approved aggregate evidence to a new file.")
    evidence.add_argument("--evidence", help="Compare a saved observation against this snapshot and cutoff.")
    verify.set_defaults(func=_verify_snapshot)


def _verify_snapshot(args):
    from .modules import Observation
    from .storage_reconciliation import check_storage_snapshot

    share = args.export_evidence is not None or args.evidence is not None
    outcome = check_storage_snapshot(read_json_object(args.input), cutoff=args.cutoff,
                                     record=lambda _: None, share=share)
    if args.export_evidence is not None:
        write_new_json(Path(args.export_evidence).expanduser(), outcome.export_observation())
    if args.evidence is not None:
        supplied = Observation.from_dict(read_json_object(args.evidence))
        if supplied.to_dict() != outcome.export_observation():
            raise ValueError("Storage evidence differs from the snapshot or cutoff")
    report = {key: outcome.output[key] for key in ("checked_at", "counts", "status")}
    report.update(counts_checked=True, cutoff=args.cutoff, receipt_id=outcome.receipt_id,
                  evidence_checked=args.evidence is not None, execution_authority_issued=False)
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
