"""Offline evidence inputs shared by the host verifier and the Planning commands."""

from __future__ import annotations

import json

from .local_files import read_json_object


def add_evidence_policy(parser):
    parser.add_argument("--evidence-from", action="append", nargs=2, metavar=("DOMAIN", "VERSION"),
                        help="Accept only direct evidence from these versions. Repeat for each allowed pair.")
    parser.add_argument("--require-evidence-domain", action="append", metavar="DOMAIN",
                        help="Require a direct observation from this domain. List allowed versions with "
                             "--evidence-from. Repeat for each required domain.")
    parser.add_argument("--require-evidence-check", action="append", nargs=2, metavar=("DOMAIN", "CHECK"),
                        help="Require direct evidence from this domain and this recorded check on every "
                             "such receipt. List allowed versions with --evidence-from. Repeat for more checks.")
    parser.add_argument("--expect-receipt-id", action="append", metavar="ID",
                        help="Trusted direct receipt ID. Repeat once per observation in --evidence order.")


def source_policy_from_args(args):
    from .modules import SourcePolicy

    pairs = getattr(args, "evidence_from", None)
    required = getattr(args, "require_evidence_domain", None)
    checks = getattr(args, "require_evidence_check", None)
    if pairs is None:
        if required is not None:
            raise ValueError("--require-evidence-domain needs allowed versions from --evidence-from")
        if checks is not None:
            raise ValueError("--require-evidence-check needs allowed versions from --evidence-from")
        return None
    return SourcePolicy(tuple(tuple(pair) for pair in pairs), required_domains=tuple(required or ()),
                        required_checks=tuple(tuple(pair) for pair in checks or ()))


def read_evidence_files(paths, *, reader=None, max_count=None):
    """Flatten files in caller order. A consumer can cap the number of observations before decoding a set."""
    from .modules import Observation, ObservationSet, Outcome

    read = read_json_object if reader is None else reader
    observations = []
    for path in paths if isinstance(paths, (list, tuple)) else [paths]:
        source = read(path)
        group = source.get("observations")
        count = len(group) if isinstance(group, list) else 1
        if max_count is not None and len(observations) + count > max_count:
            raise ValueError("Too many source observations for the knowledge ledger")
        if "observations" in source:
            observations.extend(ObservationSet.from_dict(source).observations)
            continue
        if "output" in source:
            if set(source) - {"receipt", "receipt_id", "output", "parents"}:
                raise ValueError("Ambiguous evidence input")
            outcome = Outcome(source.get("receipt"), source["output"], source.get("receipt_id"))
            source = outcome.export_observation(parents=source.get("parents", []))
        observations.append(Observation.from_dict(source))
    if len(observations) == 1:
        return observations[0]
    return ObservationSet(tuple(observations))


def add_evidence_command(sub):
    parser = sub.add_parser("evidence-verify", help="Check observations and their receipt chains offline.")
    parser.add_argument("--evidence", action="append", required=True, metavar="FILE",
                        help="Observation, observation set or local module outcome. Repeat in source order.")
    add_evidence_policy(parser)
    parser.add_argument("--evidence-summary", action="store_true",
                        help="Include direct source names, versions and recorded checks.")
    parser.set_defaults(func=_verify_evidence)


def _verify_evidence(args):
    from .modules import verify_observations

    policy = source_policy_from_args(args)
    report = verify_observations(
        read_evidence_files(args.evidence), source_policy=policy, expected_receipt_ids=args.expect_receipt_id,
        include_evidence_summary=args.evidence_summary,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
