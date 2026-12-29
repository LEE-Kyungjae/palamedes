"""Offline example using two host adapters, a synthetic inventory row and a fixed planner."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, write_generation
from palamedes_sdk.evidence_modules import capture_to_quant
from palamedes_sdk.expert_domains import planning_techniques
from palamedes_sdk.modules import Observation


def collect(output: Path, cutoff: str) -> None:
    # Only this host needs DataGround and the investment package.
    from capture_evidence_verifier import verify_capture_artifact_link
    from investment_intelligence.adapters.dataground import DataGroundEvidenceAdapter
    from provenance import apply_standard_provenance

    raw = {"symbol": "COPPER", "value": 100, "unit": "tonne"}
    checksum = fingerprint(raw)
    row = apply_standard_provenance(
        {**raw, "raw_uri": "local://inventory/record-1", "checksum": checksum,
         "claim": "The sample inventory contained 100 tonnes of copper.",
         "event_time": "2026-01-02T23:00:00Z", "known_at": "2026-01-03T00:00:00Z",
         "quality_status": "curated", "transformation_lineage": ["inventory-v1"]},
        source_id="demo-inventory", source_capture_id="capture-1",
        record_index=0, crawl_result_id="batch-1", run_id="collector-1",
    )
    artifact, = row["_source_artifacts"]
    capture = {
        "source_id": "demo-inventory", "source_capture_id": "capture-1",
        "crawl_result_id": "batch-1", "run_id": "collector-1",
        "captured_at": "2026-01-03T00:05:00Z", "content_hash": checksum,
        "artifact_manifest": [artifact],
    }
    receipts = []
    outcome = capture_to_quant(
        capture, artifact, row, cutoff=cutoff, verify_link=verify_capture_artifact_link,
        from_capture=DataGroundEvidenceAdapter.from_capture, record=receipts.append,
    )
    write_generation(output, outcome.export_observation(parents=receipts[:-1]))


class FixedPlanner:
    """Deliberately omit the citation in the draft so the revision must supply it."""

    def stream(self, messages):
        payload = json.loads(messages[-1]["content"])
        source = payload["source_observation"]
        knowledge = [{
            "item_id": "coverage", "status": "unresolved", "evidence_ids": [],
            "statement": "Other inventory dates may require different cutoffs.",
            "validation_probe": "Replay a second date with its own release time.",
        }]
        if "prior_brief" in payload:
            knowledge.append({
                "item_id": "sample", "status": "observed", "statement": source["statement"],
                "evidence_ids": [source["evidence_id"]], "validation_probe": "",
            })
        yield json.dumps({
            "plan_scale": "decision", "outcome": "Define the inventory replay cutoff.",
            "beneficiary": "Analyst reviewing the inventory series",
            "value_proposition": "Exclude inventory published after the decision.",
            "resolution_basis": {
                "uncertainty": "medium", "irreversibility": "low",
                "coordination_cost": "low", "harm_potential": "low",
                "resolution_rationale": "The replay uses a synthetic sample.",
            },
            "in_scope": ["One release"], "out_of_scope": ["Trading"],
            "success_signals": ["All retained rows were available at the cutoff."],
            "stop_conditions": ["The release time cannot be established."],
            "knowledge_ledger": knowledge, "experience_contract": None,
            "alternatives": [], "components": [], "external_dependencies": [],
            "effects": [], "phases": [], "resource_envelope": None,
            "decision_gates": [{
                "gate_id": "available", "question": "Was the row collected by the cutoff?",
                "evidence_required": "Source timestamp and capture record",
                "on_pass": "Include in the proposed replay.", "on_fail": "Exclude the row.",
                "authorizes_irreversible_effects": False,
            }],
            "planning_rationale": "One observation cannot validate the full series.",
            "execution_authority_issued": False, "mission_semantics_preserved": True,
        })


def plan(source: Path, directory: Path) -> None:
    observation = Observation.from_dict(json.loads(source.read_text(encoding="utf-8")))
    observation.checked_observation("quant")
    mission = {"mission": "Define the decision gate for data lineage in an inventory backtest."}
    domains = ("collection", "quant")
    receipts = []
    result = generate_planning_brief(
        mission, FixedPlanner(), planning_stage="direction", evidence=observation,
        techniques=planning_techniques(domains), supporting_domains=domains,
        max_calls=2, record=receipts.append,
    )
    summary = {"parents": [*observation.parents, observation.receipt],
               "receipt": receipts[0], "receipt_id": fingerprint(receipts[0])}
    directory.mkdir(parents=True, exist_ok=False)
    write_generation(directory / "mission.json", mission)
    write_generation(directory / "generation.json", result)
    write_generation(directory / "receipt.json", summary)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    producer = commands.add_parser("collect")
    producer.add_argument("output", type=Path)
    producer.add_argument("--cutoff", default="2026-01-03T00:05:00Z")
    consumer = commands.add_parser("plan")
    consumer.add_argument("source", type=Path)
    consumer.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "collect":
            collect(args.output, args.cutoff)
        else:
            plan(args.source, args.directory)
    except (ValueError, OSError, ImportError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
