"""Local module contract. Hosts supply trusted code and own receipt storage."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Callable, Optional

from palamedes_observe import fingerprint
from .expert_prompt import Technique, expert_prompt


@dataclass(frozen=True)
class Module:
    domain: str
    version: str
    techniques: tuple[Technique, ...]
    execute: Callable[[dict, dict], dict]
    verify: Callable[[dict, dict], tuple[str, ...]]

    upstream_domain: Optional[str] = None

    def __post_init__(self):
        if not self.domain.strip() or not self.version.strip():
            raise ValueError("A module requires a domain and version")
        if any(item.domain != self.domain for item in self.techniques):
            raise ValueError("Technique belongs to another module")
        if len({item.term.casefold() for item in self.techniques}) != len(self.techniques):
            raise ValueError("Duplicate module technique")


@dataclass(frozen=True)
class Outcome:
    receipt: dict
    output: Optional[dict]


def run_module(module: Module, request: str, inputs: dict, *,
               record: Callable[[dict], None], enabled: bool = True,
               parent: Optional[Outcome] = None) -> Outcome:
    """Only publish a verified result after the host accepts its receipt."""
    if "upstream" in inputs:
        raise ValueError("Reserved upstream input")
    if module.upstream_domain and (parent is None or parent.receipt.get("domain") != module.upstream_domain):
        raise ValueError("Required upstream module missing")
    if parent is not None:
        if (not parent.output or parent.receipt.get("status") != "verified"
                or parent.receipt.get("output_id") != fingerprint(parent.output)):
            raise ValueError("Invalid upstream output")
        inputs = {**inputs, "upstream": parent.output}
    snapshot = deepcopy(inputs)
    guidance = expert_prompt(request, module.domain, module.techniques, enabled=enabled)
    receipt = {
        "contract": "palamedes-module/1", "domain": module.domain, "version": module.version,
        "request_id": fingerprint(request), "input_id": fingerprint(snapshot),
        "parent_id": fingerprint(parent.receipt) if parent else None,
        "terms": [item["term"] for item in guidance.get("techniques", [])],
        "guidance_id": fingerprint(guidance),
        "execution_authority_issued": False,
    }
    phase = "execute"
    try:
        output = module.execute(deepcopy(snapshot), deepcopy(guidance))
        phase = "verify"
        if not isinstance(output, dict) or not output or output.get("execution_authority_issued"):
            raise ValueError("Expected a non-empty advisory output")
        evidence = module.verify(snapshot, deepcopy(output))
        if (not isinstance(evidence, tuple) or not evidence
                or any(not isinstance(key, str) or not key.strip() for key in evidence)):
            raise ValueError("Verification requires evidence identifiers")
        receipt.update(status="verified", output_id=fingerprint(output), evidence_ids=list(evidence))
    except Exception as exc:
        # Exceptions may contain private input, provider responses or access details.
        receipt.update(status="rejected", phase=phase, error_type=type(exc).__name__)
        record(deepcopy(receipt))
        raise
    record(deepcopy(receipt))
    return Outcome(receipt, output)
