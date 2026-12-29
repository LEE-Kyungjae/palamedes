"""Local module contract. Hosts supply trusted code and own receipt storage."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from math import isfinite
import re
from typing import Callable, Optional, Union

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


def _check_names(names):
    return (bool(names) and all(isinstance(n, str) and re.fullmatch(r"[a-z][a-z0-9_.-]*", n) for n in names)
            and len(names) == len(set(names)))


@dataclass(frozen=True)
class InputChecks:
    """Stable names of checks the host completed, without its raw verification report."""

    names: tuple[str, ...]

    def __post_init__(self):
        if not isinstance(self.names, tuple) or not _check_names(self.names):
            raise ValueError("Invalid input check names")


def _observation(output, fields, evidence_ids):
    if (not isinstance(fields, (list, tuple)) or len(fields) != 2
            or not _ids(fields) or fields[0] == fields[1]):
        raise ValueError("Expected distinct observation ID and statement fields")
    identity, statement = (output.get(key) for key in fields)
    if not _ids((identity, statement)) or identity not in evidence_ids:
        raise ValueError("Observation must cite a verified identifier and a statement")
    return {"evidence_id": identity, "statement": statement}


def _verified(receipt):
    return (isinstance(receipt, dict) and receipt.get("contract") == CONTRACT
            and receipt.get("status") == "verified"
            and receipt.get("execution_authority_issued") is False
            and "parent_id" in receipt
            and (receipt["parent_id"] is None or _ids((receipt["parent_id"],)))
            and _ids(tuple(receipt.get(key) for key in (
                "domain", "version", "input_id", "request_id", "guidance_id", "output_id")))
            and ("input_checks" not in receipt or (
                isinstance(receipt["input_checks"], list) and _check_names(receipt["input_checks"])))
            and isinstance(receipt.get("evidence_ids"), list) and _ids(receipt["evidence_ids"]))


def verify_receipt_chain(receipts, receipt_id: str) -> None:
    """Check a root-to-leaf sequence against its recorded tip. No host code is run."""
    if not isinstance(receipts, (list, tuple)) or not receipts:
        raise ValueError("Expected a receipt chain")
    previous = None
    for receipt in receipts:
        _check_data(receipt)
        if not _verified(receipt) or receipt["parent_id"] != previous:
            raise ValueError("Invalid or incomplete receipt chain")
        previous = fingerprint(receipt)
    if receipt_id != previous:
        raise ValueError("Receipt ID mismatch")


@dataclass(frozen=True)
class Module:
    domain: str
    version: str
    techniques: tuple[Technique, ...]
    execute: Callable[[dict, dict], dict]
    verify: Callable[[dict, dict], tuple[str, ...]]
    upstream_domain: Optional[str] = None
    supporting_domains: tuple[str, ...] = ()
    observation_fields: Optional[tuple[str, str]] = None
    consumes_observation: bool = False
    check_input: Optional[Callable[[dict], Optional[Union[bool, InputChecks]]]] = None

    def __post_init__(self):
        if not _ids((self.domain, self.version)):
            raise ValueError("A module requires a domain and version")
        if self.upstream_domain is not None and not _ids((self.upstream_domain,)):
            raise ValueError("Invalid upstream domain")
        if self.observation_fields is not None:
            fields = self.observation_fields
            if (not isinstance(fields, tuple) or len(fields) != 2
                    or not _ids(fields) or fields[0] == fields[1]):
                raise ValueError("Invalid observation fields")
        if type(self.consumes_observation) is not bool:
            raise ValueError("Expected a boolean observation policy")
        if not callable(self.execute) or not callable(self.verify):
            raise TypeError("Module requires execution and verification callbacks")
        if self.check_input is not None and not callable(self.check_input):
            raise TypeError("Input check must be callable")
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
class Observation:
    """A citation and its local receipt chain, without the producer's full output."""

    observation: dict
    receipt: dict
    receipt_id: str
    parents: tuple[dict, ...] = ()

    def checked_observation(self, domain: Optional[str] = None) -> dict:
        verify_receipt_chain([*self.parents, self.receipt], self.receipt_id)
        data = deepcopy(self.observation)
        fields = self.receipt.get("observation_fields")
        if (not isinstance(data, dict) or set(data) != {"evidence_id", "statement"}
                or (domain is not None and self.receipt["domain"] != domain)
                or not isinstance(fields, list) or len(fields) != 2
                or not _ids(fields) or fields[0] == fields[1]
                or self.receipt.get("observation_id") != fingerprint(data)):
            raise ValueError("Invalid source observation")
        return _observation(data, ("evidence_id", "statement"), self.receipt["evidence_ids"])

    def to_dict(self) -> dict:
        return {"observation": self.checked_observation(), "receipt": deepcopy(self.receipt),
                "receipt_id": self.receipt_id, "parents": deepcopy(list(self.parents))}

    @classmethod
    def from_dict(cls, data: dict) -> Observation:
        if not isinstance(data, dict) or not isinstance(data.get("parents", []), list):
            raise ValueError("Expected an observation and parent receipts")
        if set(data) - {"observation", "receipt", "receipt_id", "parents"}:
            raise ValueError("Unexpected observation fields")
        result = cls(deepcopy(data.get("observation")), deepcopy(data.get("receipt")),
                     data.get("receipt_id"), tuple(deepcopy(data.get("parents", []))))
        result.checked_observation()
        return result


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
        if (not _verified(receipt) or not isinstance(output, dict) or not output
                or output.get("execution_authority_issued", False) is not False
                or (domain is not None and receipt["domain"] != domain)
                or self.receipt_id != fingerprint(receipt)
                or receipt.get("output_id") != fingerprint(output)):
            raise ValueError("Invalid upstream outcome")
        return output

    def checked_observation(self, domain: Optional[str] = None) -> dict:
        """Expose only the two fields the producing module approved for citation."""
        output = self.checked_output(domain)
        observation = _observation(output, self.receipt.get("observation_fields"),
                                   self.receipt["evidence_ids"])
        if self.receipt.get("observation_id") != fingerprint(observation):
            raise ValueError("Observation fingerprint mismatch")
        return observation

    def export_observation(self, *, parents=()) -> dict:
        """Check the original result before serializing only what the next host needs."""
        if not isinstance(parents, (list, tuple)):
            raise ValueError("Expected a list of parent receipts")
        return Observation(self.checked_observation(), self.receipt, self.receipt_id, tuple(parents)).to_dict()


def run_module(module: Module, request: str, inputs: dict, *,
               record: Callable[[dict], None], enabled: bool = True,
               parent: Optional[Union[Outcome, Observation]] = None) -> Outcome:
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
        if (module.upstream_domain or module.consumes_observation) and parent is None:
            raise ValueError("Required upstream module missing")
        snapshot = deepcopy(inputs)
        _check_data(snapshot)
        if parent is not None:
            if not isinstance(parent, Outcome) and not (
                    module.consumes_observation and isinstance(parent, Observation)):
                raise ValueError("Expected an upstream outcome")
            consume = parent.checked_observation if module.consumes_observation else parent.checked_output
            snapshot["upstream"] = consume(module.upstream_domain)
            receipt["parent_id"] = parent.receipt_id
        receipt["input_id"] = fingerprint(snapshot)
        if module.check_input is not None:
            verdict = module.check_input(deepcopy(snapshot))
            if isinstance(verdict, InputChecks):
                receipt["input_checks"] = list(verdict.names)
            elif verdict is not None and verdict is not True:
                raise ValueError("Module input rejected")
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
        if module.observation_fields is not None:
            observation = _observation(output, module.observation_fields, evidence)
            receipt.update(observation_fields=list(module.observation_fields),
                           observation_id=fingerprint(observation))
        receipt.update(status="verified", output_id=fingerprint(output), evidence_ids=list(evidence))
    except Exception as exc:
        # Provider errors may include access details or request content.
        receipt.update(status="rejected", phase=phase, error_type=type(exc).__name__)
        record(deepcopy(receipt))
        raise
    outcome = Outcome(receipt, output, fingerprint(receipt))
    record(deepcopy(receipt))
    return outcome
