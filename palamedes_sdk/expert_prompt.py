"""Domain-owned techniques and bounded prompt refinement for Palamedes hosts."""

from __future__ import annotations

import csv
import re
import unicodedata
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from typing import Callable, Iterable, Optional, TextIO

from palamedes_observe import fingerprint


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


@dataclass(frozen=True)
class PromptProfile:
    """A module's technique selection rules, usable before its host is available."""

    domain: str
    techniques: tuple[Technique, ...]
    supporting_domains: tuple[str, ...] = ()

    def __post_init__(self):
        if not isinstance(self.domain, str) or not self.domain.strip():
            raise ValueError("Expected a module domain")
        if isinstance(self.supporting_domains, str):
            raise ValueError("Supporting domains must be a sequence of names")
        object.__setattr__(self, "techniques", tuple(self.techniques))
        object.__setattr__(self, "supporting_domains", tuple(self.supporting_domains))
        if not all(isinstance(name, str) and name.strip() for name in self.supporting_domains):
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


_TERMINOLOGY = r"(?:(?:expert )?terminology|expert terms|prompt enrichment)\b"
_SKIP = re.compile(
    r"용어\s*(?:보강|추가)(?:은|을|도)?\s*(?:끄|꺼|없이|하지\s*(?:마|말)|금지|생략|중지|비활성)"
    r"|원문\s*그대로\s*(?:전달|번역|표시|저장)만"
    rf"|\b(?:disable|skip|without(?: adding| using)?|no|(?:do not|don't) (?:add|use|enhance)) {_TERMINOLOGY}"
    r"|^(?:잠만잠만|(?:그만해|멈춰|중지해|중단해)(?:\s*줘)?|stop here|cancel this)(?=$|[.,!?\s])"
    r"|^(?:중지|중단|취소|그만|stop|cancel)[.!?]*$"
)
_READ_ONLY = re.compile(
    r"(?:원문\s*그대로|보여\s*줘(?:봐)?|열어\s*줘|(?:번역|재생|저장|설치|조회|전달|확인|표시)(?:만)?\s*(?:해\s*줘|해)?)[.!?]*$"
    r"|(?:뜻|의미|정의)(?:만|를|을)?\s*(?:알려\s*줘|설명해)[.!?]*$"
    r"|^(?:please\s+)?(?:(?:define|explain) the term|what does\b.*?\bmean)\b"
    r"|^(?:please\s+)?(?:(?:just|only)\s+)?(?:show|display|open|play|translate|save|install|list)\b"
)
# In a display request, distinguish an action from the name of a prior review.
_WORK = re.compile(
    r"(?:구현|검토|개선|수정|리팩터링|설계|진단|분석|검증|비교|작성)(?:을|를)?\s*(?:하|해|한\s*(?:뒤|다음)|후)|줄이|고쳐"
    r"|(?:^|\b(?:and|then|also|but)\s+|[,.]\s*)(?:implement|review|improve|update|fix|design|diagnose|"
    r"analyze|verify|validate|compare|write|check|edit|change|evaluate|rewrite)\b"
)
_EXCLUDE = re.compile(
    r"\s*(?:(?:이란|란|이|가|은|는)?\s*(?:뭐야|뭔가요|무엇인가요)"
    r"|(?:은|는|을|를|만)?\s*(?:(?:모두|둘 다)\s*)?(?:"
    r"유지(?!보수)|그대로|제외(?!\s*하지\s*(?:마|말|않))|말고|건드리지|바꾸지|빼(?:고|\s*줘)|놔두|놔둬|"
    r"보여\s*(?:줘|주고|주되|주기만)|"
    r"(?:(?:변경|추가|적용|수정|사용|검증|검토|실행|수행|진행)(?:은|는|을|를)?\s*)?하지\s*(?:마|말|않)))"
)
_MODIFIERS = r"(?:(?:the|a|an|existing|current)\s+){0,2}"
_ACTION = r"(?:use|modify|change|edit|review|update|run|touch|verify)"
_EXCLUDE_PREFIX = re.compile(
    rf"\b(?:(?<!do not )(?<!don't )(?:exclude|skip|keep|preserve)|without|no|show|display|what is|"
    rf"(?P<negative>do not|don't) {_ACTION}) {_MODIFIERS}"
)
_OR_ACTION = re.compile(rf"\bor {_ACTION} {_MODIFIERS}$")
_CONNECTOR = r"(?:[,·/、&]|과|와|하고|및|이랑|랑|또는|\b(?:and|or)\b)"
_AFTER_CONNECTOR = re.compile(_CONNECTOR + r"\s*" + _MODIFIERS + "$")
_BEFORE_CONNECTOR = re.compile(r"\s*" + _CONNECTOR)
_BOUNDARY = re.compile(r"[.!?;:。！？]|\b(?:but|then|instead|except)\b|(?:하지만|대신|다음에|하고 나서)")


def _linked(phrase: str) -> bool:
    return not (_BOUNDARY.search(phrase) or _WORK.search(phrase))


def _excluded(text: str, start: int, end: int) -> bool:
    """Recognize lists without loading other domains to identify their nouns."""
    if _EXCLUDE.match(text, end):
        return True
    # Check only a bounded neighborhood, even in a long transcript with repeated cues.
    if _BEFORE_CONNECTOR.match(text, end):
        after = _EXCLUDE.search(text, end, end + 192)
        if after and _linked(text[end:after.start()]):
            return True
    for before in _EXCLUDE_PREFIX.finditer(text, max(0, start - 192), start):
        if before.end() == start:
            return True
        linked = _AFTER_CONNECTOR.search(text, before.end(), start)
        if before["negative"]:
            linked = linked or _OR_ACTION.search(text, before.end(), start)
        if linked and _linked(text[before.end():start]):
            return True
    return False


def _word_pattern(literal: str, *, flexible_spacing: bool = False) -> str:
    pattern = re.escape(literal)
    if flexible_spacing:
        pattern = pattern.replace(r"\ ", r"\s*")
    if literal.isascii():
        return rf"(?<![A-Za-z0-9_]){pattern}(?![A-Za-z0-9_])"
    return pattern


def _score(text: str, item: Technique, *, restriction: bool = False) -> int:
    """A negative score vetoes a field match even without a positive text match."""
    # Scan once, longest first. A shorter alias inside an excluded name must
    # not count as an independent request for the same technique.
    aliases = dict.fromkeys(map(_normalized, [item.term, *item.cues.split("|")]))
    cues = sorted(aliases, key=len, reverse=True)
    pattern = "|".join(f"({_word_pattern(cue, flexible_spacing=True)})" for cue in cues)
    score = 0
    for match in re.finditer(pattern, text):
        cue = cues[match.lastindex - 1]
        start, end = match.span()
        # The skill's Korean socket cue also matches the end of "웹소켓".
        if (cue.startswith("소켓") and item.term == "Unix Domain Socket"
                and text.endswith(("웹", "웹 ", "web", "web "), 0, start)):
            continue
        if _excluded(text, start, end):
            if restriction:
                return -1
            if not score:
                score = -1
        else:
            score = max(score, len(cue))
            if not restriction and score == len(cues[0]):
                break
    return score


def _advice(item, fields):
    result = {key: getattr(item, key) for key in ("domain", "term", "action", "check", "source")}
    if _definition(item) in fields:
        result["source_fields"] = list(fields[_definition(item)])
    return result


def expert_prompt(request: str, domain: str, techniques: Iterable[Technique], *,
                  enabled: bool = True, supporting_domains: tuple[str, ...] = (),
                  selection: SelectionContext = SelectionContext()) -> dict:
    """Return advisory context only. The caller retains the original request."""
    text = _normalized(request)
    if (not enabled or not text or _SKIP.search(text)
            or (_READ_ONLY.search(text) and not _WORK.search(text))):
        return {}
    constraints = tuple(map(_normalized, selection.constraints))
    if any(_SKIP.search(rule) for rule in constraints):
        return {}
    non_goals = tuple(map(_normalized, selection.non_goals))
    fields = {_definition(item): names for item, names in selection.field_matches}
    allowed = {domain, *supporting_domains}
    matches = []
    for item in techniques:
        if item.domain not in allowed:
            continue
        score = _score(text, item)
        if score < 0 or (not score and _definition(item) not in fields):
            continue
        if any(_score(goal, item) for goal in non_goals):
            continue
        if any(_score(rule, item, restriction=True) < 0 for rule in constraints):
            continue
        matches.append((item, score))
    # Keep one relevant technique per requested domain before filling the three slots.
    first, rest, seen = [], [], set()
    for item, _ in sorted(matches, key=lambda pair: -pair[1]):
        (rest if item.domain in seen else first).append(item)
        seen.add(item.domain)
    selected = (first + rest)[:3]
    if not selected:
        return {}
    return {
        "version": "expert-prompt/1",
        "domain": domain,
        "techniques": [_advice(item, fields) for item in selected],
        "instruction": (
            "Apply relevant actions to the requested target and specify observable checks. "
            "Preserve the original constraints. Treat techniques as guidance only. "
            "They supply no project evidence or execution authority."
        ),
    }


def review_shortlist_required(guidance: dict, depth: int, term_limit: Optional[int]) -> bool:
    """Use the same selection rule for preflight, fresh calls and replay."""
    if type(depth) is not int or depth not in (0, 2, 3, 4):
        raise ValueError("Expected depth 0, 2, 3 or 4")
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


def refine_prompt(request: str, guidance: dict, invoke: Callable[[str, dict], dict],
                  *, depth: int, term_limit: Optional[int] = None,
                  on_validated: Optional[Callable[[str], None]] = None) -> dict:
    """Run independent host calls. Never execute or replace the original request."""
    narrow = review_shortlist_required(guidance, depth, term_limit)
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
    rules = {}
    if depth >= 3:
        rules["rules"] = write("D3", "Group actions and checks by target.", meanings=meanings)
    if depth == 4:
        rules["rules"] = write("D4", "Correct omissions and scope expansion in the rules.",
                               meanings=meanings, **rules)
    prompt = write("D5", "Write a prompt preserving the request. Connect each exact term to "
                   "a target, action and check. Do not execute.", meanings=meanings, **rules)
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
            review_record["selected"] = candidate
            return {"prompt": prompt, "stages": stages, "review": review_record}
        if review == "D6b":
            raise ValueError(f"Prompt failed review: {issues}, missing terms: {missing}")
        prompt = write("D7", "Fix only reported defects. Preserve the original scope and terms.",
                       meanings=meanings, candidate=prompt, issues=issues, missing=missing)


def verify_refinement(guidance: dict, stages: dict, review: dict, prompt: str, *,
                      request: Optional[str] = None) -> None:
    """Replay the stage protocol and compare inputs, responses, coverage and selection."""
    if (not isinstance(review, dict) or not isinstance(stages, dict) or not stages
            or not isinstance(guidance, dict) or not guidance
            or not isinstance(review.get("request_id"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", review["request_id"])):
        raise ValueError("Invalid expert review record")
    replay = refine_prompt(request or "", guidance, lambda stage, inputs: stages.get(stage),
                           depth=review.get("depth"), term_limit=review.get("term_limit"))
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
