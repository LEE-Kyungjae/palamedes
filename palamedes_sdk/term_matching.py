"""Select techniques by request and constraints using only the standard library."""

from __future__ import annotations

import re
import unicodedata
from typing import Callable, Iterable, Optional, Protocol, TypeVar


class _Term(Protocol):
    @property
    def domain(self) -> str: ...

    @property
    def term(self) -> str: ...

    @property
    def cues(self) -> str: ...


_Item = TypeVar("_Item", bound=_Term)
DEFAULT_CANDIDATE_LIMIT = 3


def validate_candidate_limit(limit: int) -> None:
    if type(limit) is not int or limit < 1:
        raise ValueError("Expected a positive candidate limit")


def _normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


_DO_NOT = r"(?:do not|don['’]t|never)"
_AFFIRMATIVE = r"(?<!do not )(?<!don['’]t )(?<!never )"
_TERMINOLOGY = r"(?:(?:expert |technical )?terminology|(?:expert|technical) terms|technical jargon|prompt enrichment)\b"
_PARTICLE = r"(?:은|는|을|를|만|도)?"
_NEGATIVE_SUFFIX = r"(?:지(?:는|도)?|진)\s*"
_NEGATION = _NEGATIVE_SUFFIX + r"(?:마|말|않)"
_PROHIBITION = _NEGATIVE_SUFFIX + r"(?:마|말|않(?:고|도록|게))"
_NOT_NEGATED = rf"(?!\s*(?:화)?(?:{_PARTICLE}\s*하|두)?{_NEGATION})"
_TEMPORARY = r"(?:(?:이번(?:에는|엔|에|만)|일단|잠시|여기서|당분간|지금은)\s*)?"
_OMIT = r"(?:빼(?:고|\s*(?:줘|주세요))|뺀\s*(?:뒤|다음))"
_DEFINITION = r"(?:뜻|의미|정의)(?:만|를|을|가|이)?\s*(?:뭐야|뭔가요|무엇인가요|알려|설명해)"
_SKIP = re.compile(
    rf"용어(?:를|는|의)?\s*{_TEMPORARY}(?:자동\s*)?(?:보강|추가|적용)(?:\s*기능)?{_PARTICLE}\s*"
    rf"{_TEMPORARY}(?:없이|{_OMIT}|하{_PROHIBITION}|(?:끄|꺼|금지|생략|중지|비활성){_NOT_NEGATED})"
    rf"|전문\s*용어{_PARTICLE}\s*{_TEMPORARY}(?:없이|{_OMIT}|(?:사용하|넣|쓰){_PROHIBITION})"
    r"|원문\s*그대로\s*(?:전달|번역|표시|저장)만"
    rf"|\b(?:{_AFFIRMATIVE}(?:disable|turn off|skip)|without(?: adding| using)?|no|"
    rf"{_DO_NOT} (?:add|use|enhance)) (?:any )?{_TERMINOLOGY}"
    rf"|\b{_DO_NOT} enrich (?:the |this |my )?prompt\b"
    r"|^(?:일단\s*|지금\s*)?(?:잠만잠만|(?:그만해|멈춰|중지해|중단해)(?:\s*줘)?)(?=$|[.,!?\s])"
    r"|^(?:please )?(?:stop here|cancel this)(?=$|[.,!?]|\s+(?:now|please)\b)"
    r"|^(?:중지|중단|취소|그만|(?:please )?(?:stop|cancel))[.!?]*$"
)
_STOP_ACTION = r"stop (?:the|reviewing|checking|running|using)|cancel (?:this |the )?review of"
_STOP_ONLY = re.compile(
    rf"(?:(?:please )?(?:{_STOP_ACTION}) [^.!?;:]{{1,192}}|"
    r"[^.!?;:]{1,192}(?:중지해|중단해|그만해|멈춰|취소해)(?:\s*(?:줘|주세요))?)[.!?]*"
)
_CONDITION = re.compile(r",? ?\b(?:if|when|unless|once|until|after)\b|(?:하면|되면|나면|내면|일 때)")
_DEFER_ACTION = r"(?:defer|postpone)(?: (?:checking|reviewing|running|using))?"
_DEFER_CONDITION = re.compile(r",? ?\b(?:if|when|unless)\b|(?:하면|되면|나면|내면|일 때)")
_DEFER_KO = (
    r"(?:(?:나중에|다음에|추후에?)\s*(?:(?:검토|검증|실행|작업)\s*)?(?:하고|하자|하세요|해|(?=$|[.,!?;]))"
    r"|(?:(?:뒤로|추후로|다음으로)\s*)?(?:미뤄(?!\s*두지)|미루고|미루자|미루세요))"
    r"(?:\s*(?:줘|주세요))?(?=$|[\s.,!?;])"
)
_DEFER_ONLY = re.compile(
    rf"(?:(?:please )?{_DEFER_ACTION} (?P<en>[^.!?;:]{{1,192}})|"
    rf"(?P<ko>[^.!?;:]{{1,192}}?){_DEFER_KO})[.!?]*"
)
_POSTPONE_REQUEST = re.compile(
    r"(?:(?:please )?(?:run|check|review|verify|validate) (?:the )?(?P<en>[^,.:;!?]{1,192}) later"
    r"|(?:나중에|다음에|추후에) (?P<ko>[^,.:;!?]{1,192})[을를]\s*하(?:자|세요))[.!?]*"
)
_ASK_TERM = re.compile(r"(?:please )?what is (?:a |an |the )?([^.!?;:]{1,192})[.?]*")
_READ_ONLY = re.compile(
    r"(?:원문\s*그대로|보여\s*줘(?:봐)?|열어\s*줘|(?:번역|재생|저장|설치|조회|전달|확인|표시)(?:만)?\s*(?:해\s*줘|해)?)[.!?]*$"
    rf"|{_DEFINITION}\s*(?:줘|주세요)?[.!?]*$"
    r"|(?:이란|란)\s*(?:뭐야|뭔가요|무엇인가요)[.!?]*$"
    r"|^(?:i )?(?:only |just )?(?:want|need) (?:only |just )?the definition of\b"
    r"|^(?:please\s+)?(?:(?:define|explain) the term|what does\b.*?\bmean)\b"
    r"|^(?:please\s+)?(?:(?:just|only)\s+)?(?:show|display|open|play|translate|save|install|list)\b"
)
_WORK_VERB = (
    r"(?:implement|review|improve|update|fix|design|diagnose|analyze|verify|validate|compare|"
    r"write|check|edit|change|evaluate|rewrite|deduplicate|test)"
)
# In a display request, distinguish an action from the name of a prior review.
_WORK = re.compile(
    r"(?:구현|검토|점검|개선|수정|리팩터링|설계|진단|분석|검증|비교|작성)(?:을|를)?\s*(?:하|해|한\s*(?:뒤|다음)|후)|줄이|고쳐"
    rf"|(?:^|\b(?:and|then|also|but)\s+|[,.]\s*){_WORK_VERB}\b"
)
# A request to pause a task is different from a request to design its stop
# conditions. Require an imperative, a connector or the end of the clause.
_HOLD = (
    rf"(?:제외{_NOT_NEGATED}|멈추고|멈춰|{_DEFER_KO}|"
    r"(?:생략|보류|중지|중단|취소|그만(?:\s*(?:검토|검증|실행))?)(?:해|하(?:고|되|자|세요)|합니다|(?=$|[.,!?;(])))"
)
_ALL_TOPICS = r"(?:모두|전부|(?:둘|셋)\s*다)"
_EXCLUDE = re.compile(
    r"\s*(?:(?:이란|란|이|가|은|는)?\s*(?:뭐야|뭔가요|무엇인가요)"
    rf"|(?:의\s*)?{_DEFINITION}"
    rf"|{_PARTICLE}\s*(?:{_ALL_TOPICS}\s*)?"
    rf"(?:에\s*대한\s*)?(?:(?:검토|검증|실행|작업){_PARTICLE}\s*)?{_TEMPORARY}"
    rf"(?:(?:{_ALL_TOPICS}|아예)\s*){{0,2}}(?:"
    rf"{_HOLD}|유지(?!보수)|그대로|말고|건드리지|바꾸지|{_OMIT}|놔두|놔둬|"
    rf"안\s*(?:건드리|바꾸|수정)|(?:결과|기준){_PARTICLE}\s*(?:그대로|유지(?!보수))|unchanged\b|"
    r"보여\s*(?:줘|주고|주되|주기만)|"
    rf"(?:(?:변경|추가|적용|수정|사용|검증|검토|실행|수행|진행)(?:은|는|을|를)?\s*)?하{_NEGATION}))"
)
# In "A와 B를 제외하지 말고", the suffix "하지 말" alone reverses the request.
_KEEP_LIST = re.compile(
    rf"(?:(?:제외|배제|생략|보류|취소|중단|중지|누락|연기|무시|그만){_PARTICLE}\s*하|"
    rf"빼(?:놓)?|빠[뜨트]리|건너뛰|미루|미뤄\s*두|멈추|그만두){_NEGATION}"
)
_MODIFIERS = r"(?:(?:the|a|an|existing|current)\s+){0,2}"
_LEAVE = re.compile(rf"\b{_AFFIRMATIVE}leave {_MODIFIERS}$")
_ALONE = re.compile(r" alone\b")
_ACTION = rf"(?:use|modify|run|touch|{_WORK_VERB})"
_CUE_VERB = re.compile(_ACTION + r" ")
_EXCLUDE_PREFIX = re.compile(
    rf"\b(?:{_AFFIRMATIVE}(?:exclude|skip(?: checks? for)?|keep|preserve|"
    rf"(?P<pause>{_STOP_ACTION})|(?P<defer>{_DEFER_ACTION}))|"
    r"without(?: changing| modifying| touching| reviewing| using)?|no|show(?: me)?|display|"
    r"what is|(?:explain|define) the term|the definition of|"
    rf"(?P<negative>{_DO_NOT}) {_ACTION}(?: or {_ACTION})?) {_MODIFIERS}"
)
_OR_ACTION = re.compile(rf"\bor {_ACTION} {_MODIFIERS}$")
_CONNECTOR = r"(?:[,·/、&]|과|와|하고|및|이랑|랑|또는|\b(?:and|or)\b)"
_AFTER_CONNECTOR = re.compile(_CONNECTOR + r"\s*" + _MODIFIERS + "$")
_BEFORE_CONNECTOR = re.compile(r"\s*" + _CONNECTOR)
_BOUNDARY = re.compile(
    r"[.!?;:。！？]|\b(?:but|then|instead|except)\b|(?:하지만|대신|다음에|하고 나서)|"
    r"(?:실행|진행|수행)(?:을|를)?\s*(?:하(?:고|되)|한\s*(?:뒤|다음)|후)"
)


def _linked(phrase: str) -> bool:
    return not (_BOUNDARY.search(phrase) or _WORK.search(phrase))


def _excluded(text: str, start: int, end: int) -> bool:
    """Recognize lists without loading other domains to identify their nouns."""
    if _EXCLUDE.match(text, end):
        return True
    # "Review X alone" still requests X. Require both halves of "leave X alone".
    alone = _ALONE.match(text, end)
    if alone and not _CONDITION.match(text, alone.end()) and _LEAVE.search(text, max(0, start - 192), start):
        return True
    # Check only a bounded neighborhood, even in a long transcript with repeated cues.
    if _BEFORE_CONNECTOR.match(text, end):
        after = _EXCLUDE.search(text, end, end + 192)
        if after and _linked(text[end:after.start()]) and not _KEEP_LIST.search(text, end, after.end()):
            return True
    # In "verify the checksum" the verb is part of the cue. Include it when
    # distinguishing "skip X and verify ..." from "do not ... or verify ...".
    verb = _CUE_VERB.match(text, start, end)
    target = verb.end() if verb else start
    for before in _EXCLUDE_PREFIX.finditer(text, max(0, start - 192), target):
        if before["pause"] and _CONDITION.match(text, end):
            continue
        if before["defer"] and _DEFER_CONDITION.match(text, end):
            continue
        if before.end() in (start, target):
            return True
        linked = _AFTER_CONNECTOR.search(text, before.end(), target)
        if before["negative"]:
            linked = linked or _OR_ACTION.search(text, before.end(), target)
        if linked and _linked(text[before.end():target]):
            return True
    return False


def _word_pattern(literal: str, *, flexible_spacing: bool = False) -> str:
    pattern = re.escape(literal)
    if flexible_spacing:
        pattern = pattern.replace(r"\ ", r"\s*")
    if literal.isascii():
        return rf"(?<![A-Za-z0-9_]){pattern}(?![A-Za-z0-9_])"
    return pattern


def _score(text: str, item: _Term, *, restriction: bool = False) -> int:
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


def select_techniques(
    request: str,
    techniques: Iterable[_Item],
    *,
    candidate_limit: int = DEFAULT_CANDIDATE_LIMIT,
    field_match: Optional[Callable[[_Item], bool]] = None,
    non_goals: Iterable[str] = (),
    constraints: Iterable[str] = (),
) -> list[_Item]:
    """Rank eligible rows. Callers own domain filtering, row validation and any field evidence."""
    validate_candidate_limit(candidate_limit)
    text = _normalized(request)
    if not text or _SKIP.search(text) or (_READ_ONLY.search(text) and not _WORK.search(text)):
        return []
    if _STOP_ONLY.fullmatch(text) and not _WORK.search(text) and not _CONDITION.search(text):
        return []
    # Do not let older mission fields trigger a review for a postponed task.
    # Still score explicit requests, even if a second verb is missing from _WORK.
    deferred = _DEFER_ONLY.fullmatch(text) if field_match is not None else None
    if deferred:
        topic = deferred["en"] or deferred["ko"]
        if not _WORK.search(topic) and not _DEFER_CONDITION.search(topic):
            field_match = None
    rules = tuple(map(_normalized, constraints))
    if any(_SKIP.search(rule) for rule in rules):
        return []
    goals = tuple(map(_normalized, non_goals))
    matches = []
    exact = _ASK_TERM.fullmatch(text) or _POSTPONE_REQUEST.fullmatch(text)
    topic = next(filter(None, exact.groups())) if exact else None
    for item in techniques:
        # "What is wrong with the backtest?" and "review the backtest and
        # report later" still need work. Only suppress an exact topic.
        if topic and any(_normalized(alias) == topic for alias in [item.term, *item.cues.split("|")]):
            return []
        score = _score(text, item)
        if score < 0 or (not score and (field_match is None or not field_match(item))):
            continue
        if any(_score(goal, item) for goal in goals):
            continue
        if any(_score(rule, item, restriction=True) < 0 for rule in rules):
            continue
        matches.append((item, score))
    # Cover matching domains first. Wider searches retain the initial order.
    first, rest, seen = [], [], set()
    for item, _ in sorted(matches, key=lambda pair: -pair[1]):
        (rest if item.domain in seen else first).append(item)
        seen.add(item.domain)
    return (first + rest)[:candidate_limit]
