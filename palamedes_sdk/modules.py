"""Local module contract. Hosts supply trusted code and own receipt storage."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from math import isfinite
import re
from typing import Callable, Optional, Union

from palamedes_observe import fingerprint

from .expert_prompt import PromptProfile, SelectionContext, Technique, _valid_module_identifier, expert_prompt
from .expert_review import verify_module_prompt
from .recording import Recorder, RecordRejectedError, confirm_recorded, require_recorder


CONTRACT = "palamedes-module/1"
JOIN_CONTRACT = "palamedes-module/2"
OBSERVATIONS_CONTRACT = "palamedes-observations/1"

# Whole receipts travel with an observation. Host notes belong outside this envelope.
_RECEIPT_FIELDS = frozenset({
    "contract", "domain", "version", "parent_id", "parent_ids", "execution_authority_issued",
    "request_id", "input_id", "guidance_id", "terms", "status", "output_id", "evidence_ids",
    "module_prompt_id", "module_preview_id", "input_checks", "observation_fields", "observation_id",
})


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


def _fingerprint_id(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _valid_parents(receipt):
    if receipt.get("contract") == CONTRACT:
        return ("parent_ids" not in receipt and "parent_id" in receipt
                and (receipt["parent_id"] is None or _fingerprint_id(receipt["parent_id"])))
    ids = receipt.get("parent_ids")
    return (receipt.get("contract") == JOIN_CONTRACT and "parent_id" not in receipt
            and isinstance(ids, list) and len(ids) >= 2 and all(map(_fingerprint_id, ids))
            and len(ids) == len(set(ids)))


def _valid_receipt_metadata(receipt):
    terms = receipt.get("terms")
    # The producing module checks term selection and field attribution against its guidance.
    if not _RECEIPT_FIELDS.issuperset(receipt) or not isinstance(terms, list) or (terms and not _ids(terms)):
        return False
    if "input_checks" in receipt:
        checks = receipt["input_checks"]
        if not isinstance(checks, list) or not _check_names(checks):
            return False
    if "module_prompt_id" in receipt and not _fingerprint_id(receipt["module_prompt_id"]):
        return False
    if "module_preview_id" in receipt and (
            "module_prompt_id" not in receipt or not _fingerprint_id(receipt["module_preview_id"])):
        return False
    if "observation_fields" not in receipt:
        return "observation_id" not in receipt
    fields = receipt["observation_fields"]
    return (isinstance(fields, list) and len(fields) == 2 and _ids(fields) and fields[0] != fields[1]
            and _fingerprint_id(receipt.get("observation_id")))


def _verified(receipt):
    return (isinstance(receipt, dict) and _valid_parents(receipt)
            and _valid_receipt_metadata(receipt)
            and receipt.get("status") == "verified"
            and receipt.get("execution_authority_issued") is False
            and _ids((receipt.get("domain"), receipt.get("version")))
            and all(_fingerprint_id(receipt.get(k)) for k in ("input_id", "request_id", "guidance_id", "output_id"))
            and isinstance(receipt.get("evidence_ids"), list) and _ids(receipt["evidence_ids"]))


def _parent_ids(receipt):
    if receipt["contract"] == JOIN_CONTRACT:
        return receipt["parent_ids"]
    return [] if receipt["parent_id"] is None else [receipt["parent_id"]]


def verify_receipt_chain(receipts, receipt_id: str) -> None:
    """Check the parents before each result and require exactly one recorded tip."""
    if not isinstance(receipts, (list, tuple)) or not receipts:
        raise ValueError("Expected a receipt chain")
    seen, tips = set(), set()
    for receipt in receipts:
        _check_data(receipt)
        if not _verified(receipt):
            raise ValueError("Invalid or incomplete receipt chain")
        parents = _parent_ids(receipt)
        identity = fingerprint(receipt)
        if identity in seen or not seen.issuperset(parents):
            raise ValueError("Invalid or incomplete receipt chain")
        seen.add(identity)
        tips.difference_update(parents)
        tips.add(identity)
    if len(tips) != 1:
        raise ValueError("Unlinked receipt in chain")
    if receipt_id != identity:
        raise ValueError("Receipt ID mismatch")


@dataclass(frozen=True)
class SourcePolicy:
    """Allowed direct producers, required domains and checks each of their receipts must record."""

    allowed: tuple[tuple[str, str], ...]
    required_domains: tuple[str, ...] = ()
    required_checks: tuple[tuple[str, str], ...] = ()

    def __post_init__(self):
        if (not isinstance(self.allowed, tuple) or not self.allowed
                or any(not isinstance(pair, tuple) or len(pair) != 2
                       or not all(_valid_module_identifier(value) for value in pair) for pair in self.allowed)
                or len(set(self.allowed)) != len(self.allowed)):
            raise ValueError("Expected distinct source domain and version pairs")
        domains = {domain for domain, _ in self.allowed}
        if (not isinstance(self.required_domains, tuple)
                or any(not isinstance(name, str) or name not in domains for name in self.required_domains)
                or len(set(self.required_domains)) != len(self.required_domains)):
            raise ValueError("Required source domains must be distinct and have an allowed version")
        if (not isinstance(self.required_checks, tuple)
                or any(not isinstance(pair, tuple) or len(pair) != 2
                       or not isinstance(pair[0], str) or pair[0] not in domains or not _check_names((pair[1],))
                       for pair in self.required_checks)
                or len(set(self.required_checks)) != len(self.required_checks)):
            raise ValueError("Expected distinct input checks for allowed source domains")

    def _required_domains(self):
        return set(self.required_domains).union(domain for domain, _ in self.required_checks)

    @property
    def policy_id(self) -> str:
        """Keep existing preview IDs unless the host also requires recorded checks."""
        allowed = sorted(self.allowed)
        required = sorted(self._required_domains())
        if not required:
            return fingerprint(allowed)
        policy = {"allowed": allowed, "required_domains": required}
        if self.required_checks:
            policy["required_checks"] = sorted(self.required_checks)
        return fingerprint(policy)

    def require(self, receipts: tuple[dict, ...]) -> None:
        """Check producer labels on already verified receipts. Never infer version ordering."""
        if not isinstance(receipts, tuple) or not receipts:
            raise ValueError("Source policy requires upstream evidence")
        if any(not isinstance(r, dict) or (r.get("domain"), r.get("version")) not in self.allowed
               for r in receipts):
            raise ValueError("Unsupported upstream module or version")
        missing = self._required_domains().difference(r["domain"] for r in receipts)
        if missing:
            raise ValueError("Missing required direct evidence from " + ", ".join(sorted(missing)))
        # Another citation or an ancestor cannot supply a missing check.
        for domain, name in self.required_checks:
            for receipt in receipts:
                if receipt["domain"] != domain:
                    continue
                checks = receipt.get("input_checks")
                if not isinstance(checks, list) or not _check_names(checks) or name not in checks:
                    raise ValueError(f"Missing required input check {name} for {domain}")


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

    # Existing single-observation consumers expect a mapping. Lists require an explicit opt-in.
    consumes_observation_set: bool = False
    source_policy: Optional[SourcePolicy] = None
    # Only full-output consumers may compare the direct receipt to its private output.
    check_parent: Optional[Callable[[dict, dict], Optional[bool]]] = None

    def __post_init__(self):
        if not _valid_module_identifier(self.domain) or not _valid_module_identifier(self.version):
            raise ValueError("A module requires a domain and version without surrounding whitespace")
        if self.upstream_domain is not None and not _valid_module_identifier(self.upstream_domain):
            raise ValueError("Invalid upstream domain")
        if self.source_policy is not None:
            if not isinstance(self.source_policy, SourcePolicy):
                raise ValueError("Expected a source policy")
            if self.upstream_domain and any(domain != self.upstream_domain for domain, _ in self.source_policy.allowed):
                raise ValueError("Source policy conflicts with upstream domain")
        if self.observation_fields is not None:
            fields = self.observation_fields
            if (not isinstance(fields, tuple) or len(fields) != 2
                    or not _ids(fields) or fields[0] == fields[1]):
                raise ValueError("Invalid observation fields")
        if type(self.consumes_observation) is not bool or type(self.consumes_observation_set) is not bool:
            raise ValueError("Expected a boolean observation policy")
        if self.consumes_observation and self.consumes_observation_set:
            raise ValueError("Choose either one observation or an observation set")
        if self.check_parent is not None:
            if not callable(self.check_parent):
                raise TypeError("Parent check must be callable")
            if not self.upstream_domain or self.consumes_observation or self.consumes_observation_set:
                raise ValueError("Parent check requires a full upstream outcome")
        if not callable(self.execute) or not callable(self.verify):
            raise TypeError("Module requires execution and verification callbacks")
        if self.check_input is not None and not callable(self.check_input):
            raise TypeError("Input check must be callable")
        profile = PromptProfile(self.domain, self.techniques, self.supporting_domains)
        object.__setattr__(self, "techniques", profile.techniques)
        object.__setattr__(self, "supporting_domains", profile.supporting_domains)


def _checked_projection(data, receipt, domain=None):
    if (not isinstance(data, dict) or set(data) != {"evidence_id", "statement"}
            or not _ids(data.values())
            or (domain is not None and receipt["domain"] != domain)
            or receipt.get("observation_id") != fingerprint(data)):
        raise ValueError("Invalid source observation")
    return _observation(data, ("evidence_id", "statement"), receipt["evidence_ids"])


def _unique_observations(items):
    if len({item["evidence_id"] for item in items}) != len(items):
        raise ValueError("Duplicate observation evidence ID")
    return items


def _direct_parent_receipts(receipts):
    """Resolve the direct inputs of a verified chain in consumer order."""
    by_id = {fingerprint(item): item for item in receipts[:-1]}
    return tuple(by_id[key] for key in _parent_ids(receipts[-1]))


def _evidence_summary(direct, ancestor_count, source_policy, supplied):
    """Describe already verified receipts without including observations or host IDs."""
    required = source_policy.required_checks if source_policy is not None else ()
    sources = [{
        "domain": item["domain"], "version": item["version"],
        "input_checks": list(item.get("input_checks", ())),
        "required_checks": sorted(name for domain, name in required if domain == item["domain"]),
    } for item in direct]
    return {
        "contract": "palamedes-evidence-summary/1", "direct_sources": sources,
        "ancestor_count": ancestor_count, "supplied_evidence_checked": supplied,
        "source_policy_checked": source_policy is not None, "producer_checks_repeated": False,
        "execution_authority_issued": False,
    }


def verify_parent_observations(
    receipts, receipt_id: str, observations: list[dict], *, source_policy: Optional[SourcePolicy] = None,
    expected_evidence: Optional[Union[Outcome, Observation, ObservationSet]] = None,
    include_evidence_summary: bool = False,
) -> Optional[dict]:
    """Bind citations to direct parents and optionally compare an independent source copy.

    A host may retain a complete local outcome or just the approved observations.
    Check the original projections before trusting their receipt IDs and order.
    The optional summary lists recorded producer checks in direct citation order.
    """
    if type(include_evidence_summary) is not bool:
        raise ValueError("Expected a boolean evidence summary option")
    verify_receipt_chain(receipts, receipt_id)
    direct = _direct_parent_receipts(receipts)
    if not isinstance(observations, list) or len(observations) != len(direct):
        raise ValueError("Observations must match the direct parents")
    if source_policy is not None:
        if not isinstance(source_policy, SourcePolicy):
            raise ValueError("Expected a source policy")
        source_policy.require(direct)
    _unique_observations([_checked_projection(item, parent) for item, parent in zip(observations, direct)])
    if expected_evidence is not None:
        snapshot, binding = prepare_observation_inputs({}, evidence=expected_evidence)
        if "parent_ids" in binding:
            expected_ids, expected_items = binding["parent_ids"], snapshot["upstream"]
        else:
            expected_ids, expected_items = [binding["parent_id"]], [snapshot["upstream"]]
        if expected_ids != _parent_ids(receipts[-1]) or expected_items != observations:
            raise ValueError("Recorded evidence differs from the supplied observations")
    if include_evidence_summary:
        # The chain has one consumer and no duplicates, even for a shared ancestor.
        return _evidence_summary(direct, len(receipts) - 1 - len(direct), source_policy, expected_evidence is not None)
    return None


@dataclass(frozen=True)
class Observation:
    """A citation and its local receipt chain, without the producer's full output."""

    observation: dict
    receipt: dict
    receipt_id: str
    parents: tuple[dict, ...] = ()

    def checked_observation(self, domain: Optional[str] = None) -> dict:
        verify_receipt_chain([*self.parents, self.receipt], self.receipt_id)
        return _checked_projection(self.observation, self.receipt, domain)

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
class ObservationSet:
    """Ordered citations with independent or shared ancestors. Only projections enter the consumer."""

    observations: tuple[Observation, ...]

    def __post_init__(self):
        if (not isinstance(self.observations, tuple) or len(self.observations) < 2
                or not all(isinstance(item, Observation) for item in self.observations)):
            raise ValueError("Expected at least two source observations")
        self.checked_observations()

    def checked_observations(self, domain: Optional[str] = None) -> list[dict]:
        return _unique_observations([item.checked_observation(domain) for item in self.observations])

    def receipts(self) -> list[dict]:
        """Return each ancestor once, before its dependents."""
        self.checked_observations()
        seen = {}
        for item in self.observations:
            for receipt in (*item.parents, item.receipt):
                seen[fingerprint(receipt)] = receipt
        return deepcopy(list(seen.values()))

    def to_dict(self) -> dict:
        self.checked_observations()
        return {"contract": OBSERVATIONS_CONTRACT, "observations": [item.to_dict() for item in self.observations]}

    @classmethod
    def from_dict(cls, data: dict) -> ObservationSet:
        if (not isinstance(data, dict) or set(data) != {"contract", "observations"}
                or data["contract"] != OBSERVATIONS_CONTRACT or not isinstance(data["observations"], list)):
            raise ValueError("Invalid observation set")
        return cls(tuple(Observation.from_dict(item) for item in data["observations"]))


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
            raise ValueError("Invalid upstream outcome or receipt")
        if "observation_fields" in receipt:
            projection = _observation(output, receipt["observation_fields"], receipt["evidence_ids"])
            if receipt["observation_id"] != fingerprint(projection):
                raise ValueError("Observation fingerprint mismatch")
        return output

    def checked_observation(self, domain: Optional[str] = None) -> dict:
        """Expose only the two fields the producing module approved for citation."""
        output = self.checked_output(domain)
        return _observation(output, self.receipt.get("observation_fields"), self.receipt["evidence_ids"])

    def export_observation(self, *, parents=()) -> dict:
        """Check the original result before serializing only what the next host needs."""
        if not isinstance(parents, (list, tuple)):
            raise ValueError("Expected a list of parent receipts")
        return Observation(self.checked_observation(), self.receipt, self.receipt_id, tuple(parents)).to_dict()


def _input_snapshot(inputs, parent, receipt, *, upstream_domain=None, consumes_observation=False,
                    consumes_observation_set=False, source_policy=None):
    """Bind a copy of the inputs to the verified parent before any host callback."""
    if "upstream" in inputs:
        raise ValueError("Reserved upstream input")
    if (upstream_domain or consumes_observation) and parent is None:
        raise ValueError("Required upstream module missing")
    snapshot = deepcopy(inputs)
    _check_data(snapshot)
    direct = ()
    if consumes_observation_set:
        if not isinstance(parent, ObservationSet):
            raise ValueError("Expected a verified observation set")
        snapshot["upstream"] = parent.checked_observations(upstream_domain)
        direct = tuple(item.receipt for item in parent.observations)
        del receipt["parent_id"]
        receipt.update(contract=JOIN_CONTRACT, parent_ids=[item.receipt_id for item in parent.observations])
    elif parent is not None:
        if not isinstance(parent, Outcome) and not (consumes_observation and isinstance(parent, Observation)):
            raise ValueError("Expected an upstream outcome")
        consume = parent.checked_observation if consumes_observation else parent.checked_output
        snapshot["upstream"] = consume(upstream_domain)
        direct = (parent.receipt,)
        receipt["parent_id"] = parent.receipt_id
    if source_policy is not None:
        source_policy.require(direct)
    receipt["input_id"] = fingerprint(snapshot)
    return snapshot


def prepare_observation_inputs(
    inputs: dict, *, evidence: Optional[Union[Outcome, Observation, ObservationSet]] = None,
    source_policy: Optional[SourcePolicy] = None,
) -> tuple[dict, dict]:
    """Return private inputs and a separate public summary for an observation consumer."""
    if not isinstance(inputs, dict):
        raise ValueError("Expected an input object")
    if source_policy is not None and not isinstance(source_policy, SourcePolicy):
        raise ValueError("Expected a source policy")
    binding = {"parent_id": None}
    many = isinstance(evidence, ObservationSet)
    snapshot = _input_snapshot(inputs, evidence, binding, consumes_observation_set=many,
                               consumes_observation=evidence is not None and not many, source_policy=source_policy)
    # The preview has its own contract. It never issues a module receipt.
    binding.pop("contract", None)
    binding["source_count"] = len(evidence.observations) if many else int(evidence is not None)
    if source_policy is not None:
        binding.update(source_policy_checked=True, source_policy_id=source_policy.policy_id)
    return snapshot, binding


def verify_observations(
    evidence: Union[Observation, ObservationSet], *, source_policy: Optional[SourcePolicy] = None,
    expected_receipt_ids: Optional[Union[list[str], tuple[str, ...]]] = None,
    include_evidence_summary: bool = False,
) -> dict:
    """Check incoming evidence before a consumer runs. Obtain expected IDs from a trusted record."""
    if not isinstance(evidence, (Observation, ObservationSet)):
        raise ValueError("Expected an observation or observation set with its receipt chain")
    if type(include_evidence_summary) is not bool:
        raise ValueError("Expected a boolean evidence summary option")
    if expected_receipt_ids is not None and (
            not isinstance(expected_receipt_ids, (list, tuple)) or not expected_receipt_ids
            or not all(_fingerprint_id(key) for key in expected_receipt_ids)):
        raise ValueError("Expected an ordered list of direct receipt IDs")
    # Run the same chain, projection, uniqueness and policy checks used at the handoff.
    prepare_observation_inputs({}, evidence=evidence, source_policy=source_policy)
    items = evidence.observations if isinstance(evidence, ObservationSet) else (evidence,)
    ids = tuple(item.receipt_id for item in items)
    if expected_receipt_ids is not None and tuple(expected_receipt_ids) != ids:
        raise ValueError("Direct receipt IDs differ from the expected sequence")
    # A producer can be both a direct source and an ancestor of another source.
    ancestors = {fingerprint(parent) for item in items for parent in item.parents}.difference(ids)
    report = {
        "valid": True, "source_count": len(items), "ancestor_count": len(ancestors),
        "source_policy_checked": source_policy is not None,
        "receipt_ids_checked": expected_receipt_ids is not None,
        "producer_checks_repeated": False, "execution_authority_issued": False,
    }
    if include_evidence_summary:
        direct = tuple(item.receipt for item in items)
        # No separate consumer result was provided for comparison.
        report["evidence_summary"] = _evidence_summary(direct, len(ancestors), source_policy, supplied=False)
    return report


def run_module(module: Module, request: str, inputs: dict, *,
               prepared_prompt: Optional[dict] = None,
               expected_preview: Optional[dict] = None,
               selection: SelectionContext = SelectionContext(),
               record: Recorder, enabled: bool = True,
               parent: Optional[Union[Outcome, Observation, ObservationSet]] = None) -> Outcome:
    """Only publish a verified result after the host accepts its receipt."""
    require_recorder(record)
    receipt = {
        "contract": CONTRACT, "domain": module.domain, "version": module.version,
        "parent_id": None, "execution_authority_issued": False,
    }
    phase = "input"
    try:
        if not isinstance(request, str) or not isinstance(inputs, dict):
            raise ValueError("Expected a text request and an input object")
        receipt["request_id"] = fingerprint(request)
        snapshot = _input_snapshot(
            inputs, parent, receipt, upstream_domain=module.upstream_domain,
            consumes_observation=module.consumes_observation,
            consumes_observation_set=module.consumes_observation_set, source_policy=module.source_policy,
        )
        if expected_preview is not None and prepared_prompt is None:
            raise ValueError("An expected preview requires a reviewed prompt")
        if prepared_prompt is not None:
            if not enabled:
                raise ValueError("Cannot use a reviewed prompt when guidance is disabled")
            prepared = deepcopy(prepared_prompt)
            expected = deepcopy(expected_preview)
            reviewed = verify_module_prompt(module, request, prepared, selection=selection, expected_preview=expected)
            receipt["module_prompt_id"] = fingerprint(prepared)
            if expected is not None:
                receipt["module_preview_id"] = fingerprint(expected)
        if module.check_parent is not None:
            verdict = module.check_parent(deepcopy(parent.receipt), deepcopy(snapshot["upstream"]))
            if verdict is not None and verdict is not True:
                raise ValueError("Module parent rejected")
        if module.check_input is not None:
            verdict = module.check_input(deepcopy(snapshot))
            if isinstance(verdict, InputChecks):
                receipt["input_checks"] = list(verdict.names)
            elif verdict is not None and verdict is not True:
                raise ValueError("Module input rejected")
        guidance = expert_prompt(request, module.domain, module.techniques, enabled=enabled,
                                 supporting_domains=module.supporting_domains, selection=selection)
        receipt["terms"] = [item["term"] for item in guidance.get("techniques", [])]
        receipt["guidance_id"] = fingerprint(guidance)
        if prepared_prompt is not None:
            guidance = reviewed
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
        response = record(deepcopy(receipt))
        try:
            confirm_recorded(response, "Receipt recorder")
        except RecordRejectedError as refusal:
            # Preserve the original error and its cause. Python 3.11+ also
            # displays these notes in the traceback.
            notes = vars(exc).setdefault("__notes__", [])
            if isinstance(notes, list):
                notes.append(str(refusal))
        raise
    outcome = Outcome(receipt, output, fingerprint(receipt))
    confirm_recorded(record(deepcopy(receipt)), "Receipt recorder")
    return outcome
