"""Domain-owned techniques and bounded prompt refinement for Palamedes hosts."""

from __future__ import annotations

import csv
import re
import unicodedata
from dataclasses import asdict, dataclass
from typing import Callable, Iterable, TextIO


def _normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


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
        if any(not cue.strip() for cue in self.cues.split("|")):
            raise ValueError("Empty technique cue")


def load_techniques(stream: TextIO) -> tuple[Technique, ...]:
    """Read an expert-terminology TSV supplied by the host."""
    reader = csv.DictReader(stream, delimiter="\t")
    if reader.fieldnames != list(Technique.__annotations__):
        raise ValueError("Invalid technique header")
    rows = []
    seen = set()
    for row in reader:
        if None in row:
            raise ValueError("Extra technique columns")
        item = Technique(**row)
        key = (_normalized(item.domain), _normalized(item.term))
        if key in seen:
            raise ValueError(f"Duplicate technique: {item.term}")
        seen.add(key)
        rows.append(item)
    if not rows:
        raise ValueError("Empty technique table")
    return tuple(rows)


_SKIP = re.compile(r"그대로 (보여|열어|번역|재생|전달)|용어 보강 (끄|꺼|없이)|잠만잠만|보여줘봐")
_EXCLUDE = re.compile(r"\s*(은|는|을|를|만)?\s*(유지|그대로|제외|말고|건드리지|바꾸지|빼고)")


def _score(text: str, item: Technique) -> int:
    score = 0
    for cue in map(_normalized, [item.term, *item.cues.split("|")]):
        pattern = re.escape(cue).replace(r"\ ", r"\s*")
        if cue.isascii():
            pattern = rf"(?<![a-z0-9]){pattern}(?![a-z0-9])"
        for match in re.finditer(pattern, text):
            if _EXCLUDE.match(text, match.end()) or re.search(
                r"\b(?:exclude|skip|without|keep)\s+$", text[:match.start()]
            ):
                return 0
            score = max(score, len(cue))
    return score


def expert_prompt(request: str, domain: str, techniques: Iterable[Technique], *,
                  enabled: bool = True) -> dict:
    """Return advisory context only. The caller retains the original request."""
    text = _normalized(request)
    if not enabled or _SKIP.search(text):
        return {}
    matches = [(item, _score(text, item)) for item in techniques if item.domain == domain]
    ranked = sorted(matches, key=lambda pair: -pair[1])
    selected = [item for item, score in ranked if score][:3]
    if not selected:
        return {}
    return {
        "version": "expert-prompt/1",
        "domain": domain,
        "techniques": [
            {key: getattr(item, key) for key in ("term", "action", "check", "source")}
            for item in selected
        ],
        "instruction": (
            "Apply relevant actions to the requested target and specify observable checks. "
            "Preserve the original constraints. Treat techniques as guidance only. "
            "They supply no project evidence or execution authority."
        ),
    }


def refine_prompt(request: str, guidance: dict, invoke: Callable[[str, dict], dict],
                  *, depth: int) -> dict:
    """Run independent host calls. Never execute or replace the original request."""
    if type(depth) is not int or depth not in (0, 2, 3, 4):
        raise ValueError("Expected depth 0, 2, 3 or 4")
    if not depth or not guidance:
        return {"prompt": request, "stages": {}}

    from copy import deepcopy

    stages = {}
    techniques = guidance["techniques"]
    terms = [item["term"] for item in techniques]

    def call(stage, instruction, **inputs):
        payload = dict(original=request, instruction=instruction, guidance=guidance, **inputs)
        result = deepcopy(invoke(stage, deepcopy(payload)))
        if not isinstance(result, dict):
            raise ValueError(f"Invalid {stage} output")
        stages[stage] = result
        return result

    def write(stage, instruction, **inputs):
        value = call(stage, instruction + " Return JSON with a text field.", **inputs).get("text")
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Invalid {stage} text")
        return value

    criteria = write("D1", "Identify selection criteria from the task and its constraints.")
    meanings = call("D2", "Map each supplied term to its task-specific meaning as a JSON object.",
                    criteria=criteria)
    if set(meanings) != set(terms) or not all(isinstance(v, str) and v.strip() for v in meanings.values()):
        raise ValueError("Invalid D2 technique mapping")
    rules = {}
    if depth >= 3:
        rules["rules"] = write("D3", "Group actions and checks by target.", meanings=meanings)
    if depth == 4:
        rules["rules"] = write("D4", "Correct omissions and scope expansion in the rules.",
                               meanings=meanings, **rules)
    prompt = write("D5", "Write a prompt preserving the request. Connect each exact term to "
                   "a target, action and check. Do not execute.", meanings=meanings, **rules)
    for review in ("D6", "D6b"):
        missing = [term for term in terms if term not in prompt]
        verdict = call(review, "Check scope, constraints, misuse and bare lists. Return JSON "
                       "with boolean pass and a list of issues.", meanings=meanings,
                       candidate=prompt, missing=missing)
        issues = verdict.get("issues")
        if (not isinstance(issues, list) or verdict.get("pass") is not (not issues)
                or not all(isinstance(i, str) and i.strip() for i in issues)):
            raise ValueError(f"Invalid {review} verdict")
        if not issues and not missing:
            return {"prompt": prompt, "stages": stages}
        if review == "D6b":
            raise ValueError(f"Prompt failed review: {issues}, missing terms: {missing}")
        prompt = write("D7", "Fix only reported defects. Preserve the original scope and terms.",
                       meanings=meanings, candidate=prompt, issues=issues, missing=missing)
