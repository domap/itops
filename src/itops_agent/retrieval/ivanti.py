"""Ivanti Neurons for ITSM conventions: record references and status vocabulary.

Record references
-----------------

Ivanti Neurons for ITSM numbers records per type (Incident 10234, Problem 512,
Change 3301). The index stores a canonical `record_id` = "<PREFIX>-<number>"
(INC-10234, PRB-512, CHG-3301) plus the raw `record_number`, so engineers can
write a reference any way they like:

  "incident 10234", "INC 10234", "inc-10234", "Incident #10234"  -> INC-10234
  "problem 512", "PRB512"                                        -> PRB-512
  "change 3301", "CHG-3301", "CR 3301", "RFC 3301"               -> CHG-3301
  "ticket 10234", "#10234"                                       -> number 10234, type unknown

Statuses
--------
The ingestion pipeline stores Ivanti status names lower-cased with spaces as
underscores ("Waiting for Customer" -> "waiting_for_customer"). The lists below
must match the status values configured in your Ivanti tenant.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from itops_agent.models import DocType

INCIDENT_STATUSES = ["logged", "active", "waiting_for_customer", "waiting_for_3rd_party", "resolved", "closed",
                     "cancelled"]
PROBLEM_STATUSES = ["logged", "active", "investigation", "waiting", "resolved", "closed", "cancelled"]
CHANGE_STATUSES = ["logged", "requested", "pending_approval", "approved", "scheduled", "in_progress", "implemented",
                   "review", "closed", "cancelled"]

# Words engineers use -> Ivanti statuses they mean (any record type).
STATUS_WORDS: dict[str, list[str]] = {
    "open": ["logged", "active", "waiting_for_customer", "waiting_for_3rd_party", "investigation", "waiting"],
    "active": ["active"],
    "in progress": ["active", "in_progress"],
    "waiting": ["waiting_for_customer", "waiting_for_3rd_party", "waiting"],
    "resolved": ["resolved"],
    "closed": ["closed"],
    "cancelled": ["cancelled"],
    "pending approval": ["pending_approval"],
    "approved": ["approved"],
    "scheduled": ["scheduled"],
    "implemented": ["implemented"],
}

PREFIX = {DocType.INCIDENT: "INC", DocType.PROBLEM: "PRB", DocType.CHANGE: "CHG"}
_ALIASES = {
    "INC": "INC", "INCIDENT": "INC",
    "PRB": "PRB", "PROBLEM": "PRB",
    "CHG": "CHG", "CR": "CHG", "RFC": "CHG", "CHANGE": "CHG", "CHANGE REQUEST": "CHG",
}
# Short prefixes may be glued to the number ("INC10234"). Written-out words need an explicit marker
# ("problem #512", "incident no. 812") or 4+ digits, so "change 300 settings" is not read as a ticket.
_SHORT_RE = re.compile(r"\b(INC|PRB|CHG|CR|RFC)\s*[-_:#]?\s*(\d{3,9})\b", re.I)
_WORD_RE = re.compile(
    r"\b(incident|problem|change request|change)"
    r"(?:\s*(?:no\.?|number|#|:)\s*#?\s*(\d{3,9})|\s+(\d{4,9}))\b", re.I)
_BARE_RE = re.compile(r"(?:\b(?:ticket|record)\s*(?:no\.?|number)?\s*#?\s*|(?<![\w#-])#)(\d{3,9})\b", re.I)
CANONICAL_RE = re.compile(r"^(INC|PRB|CHG)-(\d{1,9})$")


@dataclass
class RecordRefs:
    ids: list[str] = field(default_factory=list)       # canonical, type known
    numbers: list[str] = field(default_factory=list)   # type unknown ("#10234")

    def __bool__(self) -> bool:
        return bool(self.ids or self.numbers)


def canonical(prefix: str, number: str) -> str:
    return f"{_ALIASES[prefix.upper()]}-{int(number)}"


def extract_refs(text: str) -> RecordRefs:
    refs = RecordRefs()
    spans: list[tuple[int, int]] = []
    for pattern in (_SHORT_RE, _WORD_RE):
        for m in pattern.finditer(text):
            number = next(g for g in m.groups()[1:] if g)
            rid = canonical(" ".join(m.group(1).split()), number)
            spans.append(m.span())
            if rid not in refs.ids:
                refs.ids.append(rid)
    for m in _BARE_RE.finditer(text):
        if any(start <= m.start(1) < end for start, end in spans):
            continue
        num = str(int(m.group(1)))
        if num not in refs.numbers and not any(i.endswith(f"-{num}") for i in refs.ids):
            refs.numbers.append(num)
    return refs


def ref_spans(text: str) -> list[tuple[int, int]]:
    """Whole match spans of every reference pattern, including words like "incident", "ticket", "#", "no."."""
    return [m.span() for pattern in (_SHORT_RE, _WORD_RE, _BARE_RE) for m in pattern.finditer(text)]


def extract_record_ids(text: str) -> list[str]:
    return extract_refs(text).ids


def parse_one(value: str) -> tuple[str | None, str | None]:
    """A single tool argument -> (canonical id, None) or (None, bare number) or (None, None)."""
    value = value.strip()
    if value.isdigit():
        return None, str(int(value))
    refs = extract_refs(value)
    if refs.ids:
        return refs.ids[0], None
    if refs.numbers:
        return None, refs.numbers[0]
    return None, None
