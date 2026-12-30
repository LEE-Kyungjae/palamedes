"""Domain-owned techniques and bounded prompt refinement for Palamedes hosts."""

from __future__ import annotations

import csv
import re
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from typing import Callable, Iterable, Optional, TextIO

from palamedes_observe import fingerprint

from .term_matching import (
    DEFAULT_CANDIDATE_LIMIT, _normalized, _word_pattern, select_techniques, validate_candidate_limit,
)


@dataclass(frozen=True)
class Technique:
    domain: str
    term: str
    cues: str
    action: str
    check: str
    source: str

    def __post_init__(self):
        if any(not isinstance(v, str) or not v.strip() for v in asdict(self).values()):
            raise ValueError("Each technique field must contain text")
        if self.term != self.term.strip() or self.domain != self.domain.strip():
            raise ValueError("Unexpected whitespace around domain or term")
        if any(not cue.strip() for cue in self.cues.split("|")):
            raise ValueError("Empty technique cue")


def _definition(item: Technique) -> tuple[str, ...]:
    """Cues affect retrieval, never the meaning or field attribution of a technique."""
    return item.domain, item.term, item.action, item.check, item.source


def merge_techniques(items: Iterable[Technique]) -> tuple[Technique, ...]:
    """Combine trusted catalogs in order. A repeated term may add aliases only."""
    merged = {}
    for item in items:
        name = _normalized(item.term)
        prior = merged.get(name)
        if prior is None:
            merged[name] = item
        elif _definition(prior) != _definition(item):
            raise ValueError(f"Conflicting technique definitions: {prior.term}")
        elif prior.cues != item.cues:
            aliases = dict.fromkeys([*prior.cues.split("|"), *item.cues.split("|")])
            merged[name] = replace(prior, cues="|".join(aliases))
    return tuple(merged.values())


def _valid_module_identifier(value: object) -> bool:
    """Names and versions are compared verbatim in previews, receipts and source policies."""
    return isinstance(value, str) and bool(value) and value == value.strip()


@dataclass(frozen=True)
class PromptProfile:
    """A module's technique selection rules, usable before its host is available."""

    domain: str
    techniques: tuple[Technique, ...]
    supporting_domains: tuple[str, ...] = ()

    def __post_init__(self):
        if not _valid_module_identifier(self.domain):
            raise ValueError("Expected a module domain without surrounding whitespace")
        if isinstance(self.supporting_domains, str):
            raise ValueError("Supporting domains must be a sequence of names")
        object.__setattr__(self, "techniques", tuple(self.techniques))
        object.__setattr__(self, "supporting_domains", tuple(self.supporting_domains))
        if not all(_valid_module_identifier(name) for name in self.supporting_domains):
            raise ValueError("Invalid supporting domain")
        if not all(isinstance(item, Technique) for item in self.techniques):
            raise ValueError("Expected module techniques")
        domains = {item.domain for item in self.techniques}
        if domains - {self.domain, *self.supporting_domains}:
            raise ValueError("Technique belongs to another module")
        if set(self.supporting_domains) - domains:
            raise ValueError("Unknown supporting domain")
        if len({_normalized(item.term) for item in self.techniques}) != len(self.techniques):
            raise ValueError("Duplicate module technique")


@dataclass(frozen=True)
class SelectionContext:
    """A host identifies applicable techniques by field name, never by copying field values."""

    field_matches: tuple[tuple[Technique, tuple[str, ...]], ...] = ()
    non_goals: tuple[str, ...] = ()
    constraints: tuple[str, ...] = ()
    candidate_limit: int = DEFAULT_CANDIDATE_LIMIT

    def __post_init__(self):
        validate_candidate_limit(self.candidate_limit)


def load_techniques(stream: TextIO) -> tuple[Technique, ...]:
    """Read an expert-terminology TSV supplied by the host."""
    reader = csv.DictReader(stream, delimiter="\t", strict=True)
    rows = []
    seen = set()
    try:
        if reader.fieldnames != list(Technique.__annotations__):
            raise ValueError("Invalid technique header")
        for row in reader:
            if None in row:
                raise ValueError("Extra technique columns")
            item = Technique(**row)
            key = (_normalized(item.domain), _normalized(item.term))
            if key in seen:
                raise ValueError(f"Duplicate technique: {item.term}")
            seen.add(key)
            rows.append(item)
    except csv.Error as exc:
        raise ValueError("Malformed technique table") from exc
    if not rows:
        raise ValueError("Empty technique table")
    return tuple(rows)


def _advice(item, fields):
    result = {key: getattr(item, key) for key in ("domain", "term", "action", "check", "source")}
    if _definition(item) in fields:
        result["source_fields"] = list(fields[_definition(item)])
    return result


def expert_prompt(request: str, domain: str, techniques: Iterable[Technique], *,
                  enabled: bool = True, supporting_domains: tuple[str, ...] = (),
                  selection: SelectionContext = SelectionContext()) -> dict:
    """Return advisory context only. The caller retains the original request."""
    if not enabled:
        return {}
    fields = {_definition(item): names for item, names in selection.field_matches}
    allowed = {domain, *supporting_domains}
    selected = select_techniques(
        request, (item for item in techniques if item.domain in allowed),
        candidate_limit=selection.candidate_limit,
        field_match=lambda item: _definition(item) in fields,
        non_goals=selection.non_goals, constraints=selection.constraints,
    )
    if not selected:
        return {}
    return {
        "version": "expert-prompt/1",
        "domain": domain,
        **({"candidate_limit": selection.candidate_limit}
           if selection.candidate_limit != DEFAULT_CANDIDATE_LIMIT else {}),
        "techniques": [_advice(item, fields) for item in selected],
        "instruction": (
            "Apply relevant actions to the requested target and specify observable checks. "
            "Preserve the original constraints. Treat techniques as guidance only. "
            "They supply no project evidence or execution authority."
        ),
    }


def review_shortlist_required(guidance: dict, depth: int, term_limit: Optional[int], *,
                              diagnostic: bool = False, full: bool = False) -> bool:
    """Use the same selection rule for preflight, fresh calls and replay."""
    if type(depth) is not int or depth not in (0, 2, 3, 4):
        raise ValueError("Expected depth 0, 2, 3 or 4")
    if type(diagnostic) is not bool or (diagnostic and not depth):
        raise ValueError("Diagnostic review requires depth 2, 3 or 4 and a boolean flag")
    if type(full) is not bool or (full and not depth):
        raise ValueError("Full review requires depth 2, 3 or 4 and a boolean flag")
    if term_limit is None:
        return False
    if type(term_limit) is not int or term_limit < 1 or not depth:
        raise ValueError("A positive term limit requires review depth 2, 3 or 4")
    if not guidance:
        return False
    # Direct review callers can supply guidance without constructing a PromptProfile.
    items = guidance.get("techniques") if isinstance(guidance, dict) else None
    if (not isinstance(items, (list, tuple)) or not items
            or not all(isinstance(item, dict) and isinstance(item.get("term"), str)
                       and item["term"].strip() for item in items)):
        raise ValueError("A term limit requires named techniques")
    if len({_normalized(item["term"]) for item in items}) != len(items):
        raise ValueError("Duplicate candidate technique")
    return len(items) > term_limit


def _retain(guidance, terms):
    return dict(guidance, techniques=[item for item in guidance["techniques"] if item["term"] in terms])


def applied_guidance(guidance: dict, review: dict, prompt: str) -> dict:
    """Return only the selected techniques after generation or verified replay."""
    if "selected_terms" in review:
        guidance = _retain(guidance, review["selected_terms"])
    return dict(guidance, reviewed_prompt=prompt)


_DIAGNOSTIC_INSTRUCTIONS = {
    "D1": "In at most two sentences, separate the reported symptom from the constraints and say "
          "what evidence would distinguish competing hypotheses.",
    "D2": "For each term, describe an observation or experiment that separates the hypotheses. "
          "Use the request's language and keep untested causes tentative.",
    "D2b": "Prefer terms that distinguish competing causes with the available evidence.",
    "D3": "Preserve evidence sources and compare impacts and recovery options under the same conditions.",
    "D4": "Remove unsupported causes, actions and permissions. Retain falsification tests and user-visible checks.",
    "D5": "Separate observations from hypotheses. For each possible cause, give a control and a test that could "
          "disprove it. State the expected user-visible result. For changes, protect existing work, distinguish a workaround "
          "from recovery and include rollback and regression checks.",
    "D6": "Flag unsupported causes, missing falsification tests or user-visible checks, and workarounds "
          "presented as recovery. For changes, check preservation, rollback and regression coverage.",
    "D7": "When addressing the defects, keep observations separate from hypotheses and distinguish "
          "temporary workarounds from verified recovery. Keep relevant controls and regression checks.",
}


def refine_prompt(request: str, guidance: dict, invoke: Callable[[str, dict], dict],
                  *, depth: int, term_limit: Optional[int] = None,
                  diagnostic: bool = False, full: bool = False,
                  on_validated: Optional[Callable[[str], None]] = None) -> dict:
    """Run independent host calls. Never execute or replace the original request."""
    narrow = review_shortlist_required(guidance, depth, term_limit, diagnostic=diagnostic, full=full)
    if not depth or not guidance:
        return {"prompt": request, "stages": {}}

    stages = {}
    review_record = {
        "version": "expert-review/1", "depth": depth, "request_id": fingerprint(request),
        "calls": [], "candidates": {},
    }
    techniques = guidance["techniques"]
    terms = [item["term"] for item in techniques]

    def validated(stage):
        if on_validated is not None:
            on_validated(stage)

    def call(stage, instruction, **inputs):
        # The original request is common to every call. Store its digest once, separately.
        if diagnostic:
            rule = _DIAGNOSTIC_INSTRUCTIONS["D6" if stage == "D6b" else stage]
            instruction = f"{rule} {instruction}"
        parameters = dict(instruction=instruction, guidance=guidance, **inputs)
        payload = dict(original=request, **parameters)
        result = deepcopy(invoke(stage, deepcopy(payload)))
        if not isinstance(result, dict):
            raise ValueError(f"Invalid {stage} output")
        stages[stage] = result
        review_record["calls"].append({
            "stage": stage, "parameters_id": fingerprint(parameters), "response_id": fingerprint(result),
        })
        return result

    def write(stage, instruction, **inputs):
        value = call(stage, instruction + " Return JSON with a text field.", **inputs).get("text")
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Invalid {stage} text")
        validated(stage)
        return value

    criteria = write("D1", "Identify selection criteria from the task and its constraints.")
    meanings = call("D2", "Map each supplied term to its task-specific meaning as a JSON object.",
                    criteria=criteria)
    if set(meanings) != set(terms) or not all(isinstance(v, str) and v.strip() for v in meanings.values()):
        raise ValueError("Invalid D2 technique mapping")
    validated("D2")
    if narrow:
        choice = call("D2b", 'Choose the most relevant original names. Return only {"terms": ["exact name"]} '
                      "with one to term_limit distinct names. Do not add terms or rewrite meanings.",
                      criteria=criteria, meanings=meanings, term_limit=term_limit)
        selected = choice.get("terms")
        if (set(choice) != {"terms"} or not isinstance(selected, list) or not 1 <= len(selected) <= term_limit
                or not all(isinstance(name, str) and name in meanings for name in selected)
                or len(set(selected)) != len(selected)):
            raise ValueError("Invalid D2b shortlist")
        # Retain the local ranking and the exact meanings supplied by D2.
        terms = [term for term in terms if term in selected]
        meanings = {term: meanings[term] for term in terms}
        guidance = _retain(guidance, terms)
        validated("D2b")
    if term_limit is not None:
        review_record.update(version="expert-review/2", term_limit=term_limit, selected_terms=terms)
    if diagnostic:
        review_record.update(version="expert-review/3", diagnostic=True)
    if full:
        review_record.update(version="expert-review/4", full=True)
    rules = {}
    if depth >= 3:
        rules["rules"] = write("D3", "Group actions and checks by target.", meanings=meanings)
    if depth == 4:
        rules["rules"] = write("D4", "Correct omissions and scope expansion in the rules.",
                               meanings=meanings, **rules)
    prompt = write("D5", "Write a prompt preserving the request. Connect each exact term to "
                   "a target, action and check. Do not execute.", meanings=meanings, **rules)
    selected = None
    for review in ("D6", "D6b"):
        missing = [term for term in terms if not re.search(_word_pattern(term), prompt)]
        verdict = call(review, "Check scope, constraints, misuse and bare lists. Return JSON "
                       "with boolean pass and a list of issues.", meanings=meanings,
                       candidate=prompt, missing=missing)
        issues = verdict.get("issues")
        if (not isinstance(issues, list) or verdict.get("pass") is not (not issues)
                or not all(isinstance(i, str) and i.strip() for i in issues)):
            raise ValueError(f"Invalid {review} verdict")
        validated(review)
        candidate = "D5" if review == "D6" else "D7"
        review_record["candidates"][candidate] = {"missing_terms": missing, "review": review}
        if not issues and not missing:
            selected = candidate
        if review == "D6b" or (selected and not full):
            break
        revision = ("Write a second candidate. Address reported defects. If the first passed, clarify its "
                    "observable checks. Preserve the original scope, constraints and exact terms. Do not execute."
                    if full else "Fix only reported defects. Preserve the original scope and terms.")
        prompt = write("D7", revision, meanings=meanings, candidate=prompt, issues=issues, missing=missing)
    if selected is None:
        # Provider issues may quote private input. They belong in the host's review records.
        raise ValueError(f"Prompt failed review: {len(issues)} issues, {len(missing)} missing terms")
    review_record["selected"] = selected
    return {"prompt": stages[selected]["text"], "stages": stages, "review": review_record}


def verify_refinement(guidance: dict, stages: dict, review: dict, prompt: str, *,
                      request: Optional[str] = None) -> None:
    """Replay the stage protocol and compare inputs, responses, coverage and selection."""
    if (not isinstance(review, dict) or not isinstance(stages, dict) or not stages
            or not isinstance(guidance, dict) or not guidance
            or not isinstance(review.get("request_id"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", review["request_id"])):
        raise ValueError("Invalid expert review record")
    replay = refine_prompt(request or "", guidance, lambda stage, inputs: stages.get(stage),
                           depth=review.get("depth"), term_limit=review.get("term_limit"),
                           diagnostic=review.get("diagnostic", False), full=review.get("full", False))
    if replay["stages"] != stages or replay["prompt"] != prompt:
        raise ValueError("Expert review stage or selected prompt mismatch")
    expected = replay["review"]
    actual = dict(review)
    if request is None:
        # Without the mission, only the per-stage parameters can be reconstructed.
        expected.pop("request_id")
        actual.pop("request_id")
    if fingerprint(actual) != fingerprint(expected):
        raise ValueError("Expert review record mismatch")
