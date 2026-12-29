"""Local module contract. Hosts supply trusted code and own receipt storage."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from math import isfinite
from typing import Callable, Optional

from palamedes_observe import fingerprint

from .expert_prompt import Technique, _normalized, expert_prompt


CONTRACT = "palamedes-module/1"


def _check_data(value):
    """Avoid coercions such as non-string keys or non-finite JSON numbers in fingerprints."""
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("Module data requires string keys")
            _check_data(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_data(item)
    elif isinstance(value, float):
        if not isfinite(value):
            raise ValueError("Module data requires finite numbers")
    elif value is not None and not isinstance(value, (str, int)):
        raise ValueError("Expected JSON-compatible module data")


def _ids(values):
    return bool(values) and all(isinstance(key, str) and key.strip() for key in values)


@dataclass(frozen=True)
class Module:
    domain: str
    version: str
    techniques: tuple[Technique, ...]
    execute: Callable[[dict, dict], dict]
    verify: Callable[[dict, dict], tuple[str, ...]]
    upstream_domain: Optional[str] = None
    supporting_domains: tuple[str, ...] = ()

    def __post_init__(self):
        if not _ids((self.domain, self.version)):
            raise ValueError("A module requires a domain and version")
        if self.upstream_domain is not None and not _ids((self.upstream_domain,)):
            raise ValueError("Invalid upstream domain")
        if not callable(self.execute) or not callable(self.verify):
            raise TypeError("Module requires execution and verification callbacks")
        object.__setattr__(self, "techniques", tuple(self.techniques))
        if isinstance(self.supporting_domains, str):
            raise ValueError("Supporting domains must be a sequence of names")
        object.__setattr__(self, "supporting_domains", tuple(self.supporting_domains))
        domains = {item.domain for item in self.techniques}
        if domains - {self.domain, *self.supporting_domains}:
            raise ValueError("Technique belongs to another module")
        if set(self.supporting_domains) - domains:
            raise ValueError("Unknown supporting domain")
        if len({_normalized(item.term) for item in self.techniques}) != len(self.techniques):
            raise ValueError("Duplicate module technique")


@dataclass(frozen=True)
class Outcome:
    receipt: dict
    output: dict
    receipt_id: str = ""

    def checked_output(self, domain: Optional[str] = None) -> dict:
        """Check for changed local data. Fingerprints do not authenticate a remote producer."""
        receipt, output = deepcopy(self.receipt), deepcopy(self.output)
        _check_data(receipt)
        _check_data(output)
        if (not isinstance(receipt, dict) or not isinstance(output, dict) or not output
                or receipt.get("contract") != CONTRACT
                or receipt.get("status") != "verified"
                or receipt.get("execution_authority_issued") is not False
                or output.get("execution_authority_issued", False) is not False
                or not _ids((receipt.get("domain"), receipt.get("version")))
                or (domain is not None and receipt["domain"] != domain)
                or not isinstance(receipt.get("evidence_ids"), list)
                or not _ids(receipt["evidence_ids"])
                or self.receipt_id != fingerprint(receipt)
                or receipt.get("output_id") != fingerprint(output)):
            raise ValueError("Invalid upstream outcome")
        return output


def run_module(module: Module, request: str, inputs: dict, *,
               record: Callable[[dict], None], enabled: bool = True,
               parent: Optional[Outcome] = None) -> Outcome:
    """Only publish a verified result after the host accepts its receipt."""
    if not callable(record):
        raise TypeError("A receipt recorder is required")
    receipt = {
        "contract": CONTRACT, "domain": module.domain, "version": module.version,
        "parent_id": None, "execution_authority_issued": False,
    }
    phase = "input"
    try:
        if not isinstance(request, str) or not isinstance(inputs, dict):
            raise ValueError("Expected a text request and an input object")
        receipt["request_id"] = fingerprint(request)
        if "upstream" in inputs:
            raise ValueError("Reserved upstream input")
        if module.upstream_domain and parent is None:
            raise ValueError("Required upstream module missing")
        snapshot = deepcopy(inputs)
        _check_data(snapshot)
        if parent is not None:
            snapshot["upstream"] = parent.checked_output(module.upstream_domain)
            receipt["parent_id"] = parent.receipt_id
        receipt["input_id"] = fingerprint(snapshot)
        guidance = expert_prompt(request, module.domain, module.techniques, enabled=enabled,
                                 supporting_domains=module.supporting_domains)
        receipt["terms"] = [item["term"] for item in guidance.get("techniques", [])]
        receipt["guidance_id"] = fingerprint(guidance)
        phase = "execute"
        output = deepcopy(module.execute(deepcopy(snapshot), guidance))
        phase = "verify"
        if (not isinstance(output, dict) or not output
                or output.get("execution_authority_issued", False) is not False):
            raise ValueError("Expected a non-empty advisory output")
        _check_data(output)
        evidence = module.verify(snapshot, deepcopy(output))
        if not isinstance(evidence, tuple) or not _ids(evidence):
            raise ValueError("Verification requires evidence identifiers")
        receipt.update(status="verified", output_id=fingerprint(output), evidence_ids=list(evidence))
    except Exception as exc:
        # Provider errors may include access details or request content.
        receipt.update(status="rejected", phase=phase, error_type=type(exc).__name__)
        record(deepcopy(receipt))
        raise
    outcome = Outcome(receipt, output, fingerprint(receipt))
    record(deepcopy(receipt))
    return outcome
