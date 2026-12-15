"""Deterministic query understanding.

Runs before any LLM call so the cheap, exact signals (ticket IDs, dates,
priorities, statuses) are never left to model interpretation.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from itops_agent.models import (
    DocType,
    Intent,
    IntentClassification,
    QueryAnalysis,
    SearchFilters,
    SourceSystem,
    TimeWindow,
)
from itops_agent.retrieval.ivanti import STATUS_WORDS, extract_refs, ref_spans

ACRONYMS: dict[str, str] = {
    "cr": "change request",
    "rfc": "change request",
    "sop": "standard operating procedure runbook",
    "rca": "root cause analysis",
    "ke": "known error",
    "p1": "priority 1 critical",
    "p2": "priority 2 high",
    "db": "database",
    "k8s": "kubernetes",
    "dns": "domain name system",
    "vpn": "virtual private network",
    "sso": "single sign-on",
    "oom": "out of memory",
    "ssl": "tls certificate",
    "cpu": "processor utilisation",
    "lb": "load balancer",
}

INTENT_PATTERNS: list[tuple[Intent, re.Pattern[str]]] = [
    (Intent.CHANGE_CORRELATION, re.compile(
        r"\b(what changed|recent changes?|deploy(ed|ment)?s?|changes? (on|to|for)|maintenance window|rollback)\b",
        re.I)),
    (Intent.ROOT_CAUSE, re.compile(r"\b(root cause|rca|why did|known error|underlying cause)\b", re.I)),
    (Intent.HOW_TO, re.compile(
        r"\b(how (do|to|can|should)|steps? to|procedure|sop|runbook|playbook|guide|process for|restart|failover)\b",
        re.I)),
    (Intent.STATUS, re.compile(r"\b(status|state of|is .* (open|closed|resolved)|still open|who is working)\b", re.I)),
    (Intent.TROUBLESHOOT, re.compile(
        r"\b(errors?|fail(s|ing|ed|ures?)?|down|outages?|slow(ness)?|time ?outs?|latency|not working|unable|"
        r"cannot|can't|crash(es|ed|ing)?|exceptions?|alerts?|alarms?|5\d\d|4\d\d|similar incidents?|"
        r"seen this before|degraded|unreachable|throwing)\b", re.I)),
]

# Record-type words are a search hint (QueryAnalysis.record_types), never an intent: "CR 71862" and
# "incident 1710304" must route the same way. Plain "change" and "problem" are too common to count
# ("change" / "problem" only before a ticket number: "change 71862", "problem 5120", "problem #512").
RECORD_TYPE_PATTERNS: list[tuple[DocType, re.Pattern[str]]] = [
    (DocType.INCIDENT, re.compile(r"\b(?:incidents?|incs?)(?![a-z])", re.I)),
    (DocType.PROBLEM, re.compile(
        r"\b(?:problem (?:records?|tickets?)\b|prbs?(?![a-z])|"
        r"problem(?=\s*(?:no\.?|number|[#:])\s*#?\s*\d{3,9}\b|\s+\d{4,9}\b))", re.I)),
    (DocType.CHANGE, re.compile(
        r"\b(?:change requests?\b|crs?(?![a-z])|chgs?(?![a-z])|rfcs?(?![a-z])|"
        r"change(?=\s*(?:no\.?|number|[#:])\s*#?\s*\d{3,9}\b|\s+\d{4,9}\b))", re.I)),
]
# A question that is only a number (5-9 digits) plus lookup words is a ticket lookup: "1710304",
# "summarise 1710304". A number inside a sentence ("PO 4502229286 stuck", "error 503") is not.
_LONE_NUMBER_RE = re.compile(r"(?<![\w#-])(\d{5,9})(?![\w-])")

PRIORITY_RE = re.compile(r"\b(?:p|priority\s*)([1-5])\b", re.I)
RELATIVE_RE = re.compile(r"\b(?:last|past|previous)\s+(\d+)?\s*(hour|day|week|month|year)s?\b", re.I)
KEYWORD_WINDOWS = {"today": 1, "yesterday": 2, "this week": 7, "this month": 31}

DEFAULT_CLARIFICATION = (
    "Could you add a bit more detail - for example the affected service or application, the error "
    "message, or an Ivanti incident, problem or change number?"
)
# Classifier time-window buckets -> fixed lookback (no clock or timezone math in the model).
TIME_WINDOW_DELTAS: dict[TimeWindow, timedelta | None] = {
    "none": None,
    "last_hour": timedelta(hours=1),
    "today": timedelta(days=1),
    "last_24h": timedelta(days=1),
    "last_7d": timedelta(days=7),
    "last_30d": timedelta(days=31),  # matches the regex month
    "last_90d": timedelta(days=90),
    "last_year": timedelta(days=365),
}
MAX_CLARIFICATION_CHARS = 300

# Intent gate (AD-21): words and time phrases that mean a question is not literal enough for the regex alone.
# Plain "change" is not a cue ("status of the database migration change" stays literal).
CUE_RE = re.compile(
    r"\b(after|since|again|keeps?|recur\w*|why|patch\w*|upgrad\w*|releas\w*|maintenance|changed|caused)\b", re.I)
# Time phrases _time_window does not parse; they only matter while no regex window was found.
UNPARSED_TIME_RE = re.compile(
    r"\b((?:this morning|this afternoon|last night|tonight|overnight|(?:last )?weekend|midnight|noon|"
    r"(?:mon|tues|wednes|thurs|fri|satur|sun)days?|\d{1,2}\s?[ap]m|\d{1,2}:\d{2}|"
    r"\d+\s+(?:minutes?|hours?|days?|weeks?)\s+ago)\b|\d{1,2}\s?[ap]\.m\.)", re.I)
# Words that do not name anything specific. A literal question needs at least one other word (a service,
# host, error code, ...) or a ticket ref; otherwise it is too vague for the regex alone and goes to the
# classifier, which can ask the engineer to clarify ("it's not working", "app is down").
GENERIC_WORDS = frozenset({
    "it", "its", "this", "that", "these", "those", "the", "a", "an", "my", "our", "your", "their", "me", "us",
    "i", "we", "you", "they", "im", "app", "apps", "application", "applications", "system", "systems", "server",
    "servers", "service", "services", "site", "website", "web", "portal", "tool", "tools", "thing", "things",
    "stuff", "issue", "issues", "problem", "problems", "error", "errors", "not", "working", "work", "works",
    "getting", "get", "got", "is", "was", "are", "were", "be", "been", "do", "does", "did", "how", "what", "why",
    "when", "where", "who", "which", "can", "could", "should", "would", "will", "fix", "fixing", "fixed", "help",
    "please", "any", "some", "all", "just", "still", "now", "really", "very", "seems", "seem", "there", "here",
    "with", "for", "on", "in", "at", "of", "to", "from", "and", "or", "but", "so", "up", "down", "slow", "dont",
    "cant", "wont", "isnt", "didnt", "doesnt", "wasnt", "werent", "arent", "havent", "hasnt", "couldnt",
    "shouldnt", "wouldnt", "ive", "youre", "theyre", "thats", "am", "ok", "okay", "today", "everyone",
    "everything", "everywhere", "someone", "anyone", "nobody", "user", "users", "asap", "urgent", "also", "too",
})
_SUBJECT_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9\-_.]*")


_HTTP_CODE_RE = re.compile(r"\b[45]\d\d\b")


def _has_subject(text: str) -> bool:
    """True when something specific remains after dropping intent-pattern words and generic words.

    An HTTP-style error code (4xx/5xx) counts as specific. Redaction placeholders ([REDACTED_EMAIL]) and
    contractions ("didn't" -> "didnt") do not.
    """
    if _HTTP_CODE_RE.search(text):
        return True
    rest = text.replace("'", "").replace("\u2019", "")
    for _intent, pattern in INTENT_PATTERNS:
        rest = pattern.sub(" ", rest)
    for _type, pattern in RECORD_TYPE_PATTERNS:
        rest = pattern.sub(" ", rest)
    return any(len(w) >= 2 and w not in GENERIC_WORDS and not w.startswith("redacted")
               for w in _SUBJECT_TOKEN_RE.findall(rest.lower()))


LOOKUP_WORDS = frozenset({
    "summarise", "summarize", "summary", "show", "open", "get", "details", "detail", "what", "is", "are",
    "status", "of", "the", "for", "about", "on", "compare", "and", "vs", "versus", "tell", "me", "please",
    "check", "find", "look", "lookup",
})


def record_types_in(text: str) -> list[DocType]:
    return [t for t, pattern in RECORD_TYPE_PATTERNS if pattern.search(text)]


def lone_numbers(text: str) -> list[str]:
    """Ticket numbers in a question that is only numbers and lookup words ("1710304", "summarise 1710304")."""
    numbers = _LONE_NUMBER_RE.findall(text)
    if not numbers:
        return []
    words = re.findall(r"[a-z]+", _LONE_NUMBER_RE.sub(" ", text).lower())
    if any(len(w) >= 3 and w not in LOOKUP_WORDS for w in words) or re.search(r"\d", _LONE_NUMBER_RE.sub(" ", text)):
        return []
    return list(dict.fromkeys(str(int(n)) for n in numbers))


def _now() -> datetime:
    return datetime.now(UTC)


def _time_window(text: str, now: datetime) -> datetime | None:
    lowered = text.lower()
    for word, days in KEYWORD_WINDOWS.items():
        if word in lowered:
            return now - timedelta(days=days)
    m = RELATIVE_RE.search(text)
    if not m:
        return None
    n = int(m.group(1) or 1)
    unit = m.group(2).lower()
    delta = {
        "hour": timedelta(hours=n), "day": timedelta(days=n), "week": timedelta(weeks=n),
        "month": timedelta(days=31 * n), "year": timedelta(days=365 * n),
    }[unit]
    return now - delta


def _intent(text: str, has_refs: bool) -> Intent:
    for intent, pattern in INTENT_PATTERNS:
        if pattern.search(text):
            # "Summarise incident 10234 and how to fix it" still wants the record first.
            if has_refs and intent in (Intent.TROUBLESHOOT, Intent.GENERAL):
                return Intent.LOOKUP
            return intent
    return Intent.LOOKUP if has_refs else Intent.GENERAL


def _doc_types_for(intent: Intent) -> list[DocType]:
    return {
        Intent.HOW_TO: [DocType.SOP],
        Intent.ROOT_CAUSE: [DocType.PROBLEM, DocType.INCIDENT],
        Intent.CHANGE_CORRELATION: [DocType.CHANGE],
        Intent.TROUBLESHOOT: [],  # incidents + problems + SOPs all useful
        Intent.STATUS: [DocType.INCIDENT, DocType.PROBLEM, DocType.CHANGE],
    }.get(intent, [])


def doc_types_for_intents(intents: Iterable[Intent], record_types: Iterable[DocType] = ()) -> list[DocType]:
    """Union of the doc types each intent wants, plus the record types the engineer named.

    An intent with no restriction ([]) drops the intent restriction; then only the named record types (if
    any) restrict the filter. Named record types ("CR", "incident") fill an unrestricted filter and extend a
    restricted one ("runbook for the CR process" -> SOPs and changes).
    """
    out: list[DocType] = []
    for intent in intents:
        types = _doc_types_for(intent)
        if not types:
            out = []
            break
        out += [t for t in types if t not in out]
    return out + [t for t in record_types if t not in out]


def analyze_query(question: str, now: datetime | None = None) -> QueryAnalysis:
    now = now or _now()
    text = " ".join(question.split())
    refs = extract_refs(text)
    if not refs:
        refs.numbers = lone_numbers(text)
    intent = _intent(text, bool(refs))
    record_types = record_types_in(text)

    filters = SearchFilters(doc_types=doc_types_for_intents([intent], record_types))
    lowered = text.lower()
    if "confluence" in lowered:
        filters.source_systems.append(SourceSystem.CONFLUENCE)
    if "sharepoint" in lowered:
        filters.source_systems.append(SourceSystem.SHAREPOINT)
    filters.priorities = [m for m in PRIORITY_RE.findall(text)]
    filters.statuses = sorted({s for word, statuses in STATUS_WORDS.items()
                               if re.search(rf"\b{word}\b", lowered) for s in statuses})
    filters.updated_after = _time_window(text, now)

    expansions = [ACRONYMS[tok] for tok in re.findall(r"[a-z0-9]+", lowered) if tok in ACRONYMS]

    needs_clarification = False
    clarification = None
    content_words = [w for w in re.findall(r"[a-zA-Z]{3,}", text)]
    if not refs and len(content_words) < 2:
        needs_clarification = True
        clarification = DEFAULT_CLARIFICATION

    return QueryAnalysis(
        original=question,
        normalized=text,
        intent=intent,
        record_ids=refs.ids,
        record_numbers=refs.numbers,
        record_types=record_types,
        filters=filters,
        expansions=expansions,
        needs_clarification=needs_clarification,
        clarification_question=clarification,
    )


def _clean(text: str | None) -> str | None:
    return (text or "").strip() or None


def merge_classification(analysis: QueryAnalysis, cls: IntentClassification,
                         now: datetime | None = None) -> QueryAnalysis:
    """Merge the classifier's result into the regex analysis (returns a new QueryAnalysis).

    Regex keeps the exact signals: record ids/numbers, priorities, statuses, acronym expansions and an
    explicit time window. The model contributes intents, service, symptom, scope, clarification and
    suggested skills.
    """
    now = now or _now()
    rules = analysis.intent
    has_refs = bool(analysis.record_ids or analysis.record_numbers)

    if has_refs and rules == Intent.LOOKUP:
        primary, secondary = Intent.LOOKUP, [cls.primary_intent, *cls.secondary_intents]
    elif cls.primary_intent == Intent.GENERAL and rules != Intent.GENERAL:
        primary, secondary = rules, list(cls.secondary_intents)
    else:
        primary, secondary = cls.primary_intent, list(cls.secondary_intents)
        if rules not in (primary, Intent.GENERAL):
            secondary.append(rules)
    secondaries: list[Intent] = []
    for i in secondary:
        if i not in (primary, Intent.GENERAL) and i not in secondaries:
            secondaries.append(i)

    filters = analysis.filters.model_copy(deep=True)
    filters.doc_types = doc_types_for_intents([primary, *secondaries], analysis.record_types)
    delta = TIME_WINDOW_DELTAS.get(cls.time_window)
    if filters.updated_after is None and delta is not None:
        filters.updated_after = now - delta

    needs_clarification = (analysis.needs_clarification or cls.needs_clarification) and not has_refs
    clarification = None
    if needs_clarification:
        if analysis.needs_clarification:
            clarification = analysis.clarification_question
        else:
            q = _clean(cls.clarification_question)
            clarification = q[:MAX_CLARIFICATION_CHARS] if q else None

    return analysis.model_copy(update={
        "intent": primary,
        "secondary_intents": secondaries,
        "rules_intent": rules,
        "intent_source": "llm",
        "filters": filters,
        "needs_clarification": needs_clarification,
        "clarification_question": clarification,
        "service": _clean(cls.service),
        "symptom": _clean(cls.symptom),
        "suggested_skills": list(cls.suggested_skills),
        "in_scope": cls.in_scope,
    })


@dataclass(frozen=True)
class IntentRoute:
    route: Literal["rules", "llm"]
    reason: str


def _is_refs_lookup(text: str) -> bool:
    """Only ticket refs and lookup words: "compare INC-10234 and INC-10240", "ticket #3301"."""
    spans = sorted(ref_spans(text))
    rest, pos = [], 0
    for start, end in spans:
        if start >= pos:
            rest.append(text[pos:start])
        pos = max(pos, end)
    rest.append(text[pos:])
    words = re.findall(r"[a-z]+", " ".join(rest).lower())
    return not any(len(w) >= 3 and w not in LOOKUP_WORDS for w in words)


def route_intent(analysis: QueryAnalysis) -> IntentRoute:
    """Deterministic gate: literal questions keep the regex analysis; everything else goes to the classifier.

    Reason precedence: refs-lookup -> cue -> time -> refs -> no-subject -> no-pattern / multi-pattern ->
    single-pattern. Any other question with a ticket ref stays on the rules route ("refs"), whatever the
    ticket type and extra words: the named records are fetched first.
    """
    text = analysis.normalized
    if (analysis.record_ids or analysis.record_numbers) and _is_refs_lookup(text):
        return IntentRoute("rules", "refs-lookup")
    cues = [m.group(1).lower() for m in CUE_RE.finditer(text)]
    if cues:
        return IntentRoute("llm", "cue:since" if "since" in cues else f"cue:{cues[0]}")
    if analysis.filters.updated_after is None and (m := UNPARSED_TIME_RE.search(text)):
        return IntentRoute("llm", f"time:{' '.join(m.group(1).lower().split())}")
    if analysis.record_ids or analysis.record_numbers:
        return IntentRoute("rules", "refs")
    if not _has_subject(text):
        return IntentRoute("llm", "no-subject")
    matched = [intent for intent, pattern in INTENT_PATTERNS if pattern.search(text)]
    if not matched:
        return IntentRoute("llm", "no-pattern")
    if len(matched) > 1:
        return IntentRoute("llm", "multi-pattern")
    return IntentRoute("rules", f"single-pattern:{matched[0].value}")
