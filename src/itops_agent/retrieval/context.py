"""Choose which retrieved chunks the Summary Agent sees.

Goals: most relevant first, no single document dominating, a mix of record
types when the intent benefits from it (e.g. troubleshooting wants a past
incident AND the SOP), and a hard token budget.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from itops_agent.models import DocType, Intent, KnowledgeDocument, SearchHit

CHARS_PER_TOKEN = 4
PART_OVERHEAD_TOKENS = 20    # "Part i of n" marker + block framing
RECORD_OVERHEAD_TOKENS = 300  # metadata block, title, source

DIVERSITY: dict[Intent, list[DocType]] = {
    Intent.TROUBLESHOOT: [DocType.INCIDENT, DocType.SOP, DocType.PROBLEM],
    Intent.ROOT_CAUSE: [DocType.PROBLEM, DocType.INCIDENT],
    Intent.CHANGE_CORRELATION: [DocType.CHANGE, DocType.INCIDENT],
    Intent.LOOKUP: [DocType.INCIDENT, DocType.PROBLEM, DocType.CHANGE],
}


def _tokens(hit: SearchHit) -> int:
    return (len(hit.doc.body) + len(hit.doc.title) + 300) // CHARS_PER_TOKEN


def select_evidence(ranked: list[SearchHit], intent: Intent | Sequence[Intent], top_k: int, per_doc: int,
                    token_budget: int, pinned_ids: list[str] | None = None) -> list[SearchHit]:
    # Intent is a StrEnum, so a plain Sequence check would iterate its characters.
    intents = [intent] if isinstance(intent, Intent) else list(intent)
    reserve: list[DocType] = []
    for i in intents:
        reserve += [t for t in DIVERSITY.get(i, []) if t not in reserve]
    pinned = {p.upper() for p in (pinned_ids or [])}
    chosen: list[SearchHit] = []
    per_parent: dict[str, int] = {}
    used = 0

    def take(hit: SearchHit) -> bool:
        nonlocal used
        if hit in chosen or per_parent.get(hit.doc.parent_id, 0) >= per_doc:
            return False
        cost = _tokens(hit)
        if used + cost > token_budget and chosen:
            return False
        chosen.append(hit)
        per_parent[hit.doc.parent_id] = per_parent.get(hit.doc.parent_id, 0) + 1
        used += cost
        return True

    # 1. Records the engineer asked about by id always go in.
    for h in ranked:
        if h.doc.record_id and h.doc.record_id.upper() in pinned:
            take(h)
    # 2. Best hit of each useful type, so one type cannot crowd out the others.
    for doc_type in reserve:
        best = next((h for h in ranked if h.doc.doc_type == doc_type and h not in chosen), None)
        if best and len(chosen) < top_k:
            take(best)
    # 3. Fill the rest by relevance.
    for h in ranked:
        if len(chosen) >= top_k:
            break
        take(h)
    return chosen


# ---------------------------------------------------------------- whole-record evidence

def _part_tokens(doc: KnowledgeDocument) -> int:
    return len(doc.body) // CHARS_PER_TOKEN + PART_OVERHEAD_TOKENS


def record_tokens(parts: Sequence[KnowledgeDocument]) -> int:
    return RECORD_OVERHEAD_TOKENS + sum(_part_tokens(p) for p in parts)


@dataclass
class AssemblyReport:
    budget: int = 0                    # effective budget after any dynamic growth
    tokens: int = 0                    # estimated evidence tokens actually used
    parts: int = 0                     # chunks handed to the Summary Agent
    grew: bool = False                 # budget was raised to fit required records
    dropped: list[str] = field(default_factory=list)   # parent ids left out (did not fit whole)
    trimmed: list[str] = field(default_factory=list)   # citation titles of records cut at the ceiling


def _trim(parts: list[KnowledgeDocument], matched: set[int], room: int) -> list[KnowledgeDocument]:
    """Fit an oversized record into `room` tokens: matched chunks first, then chunk 0 (the record header:
    symptoms, description), then the rest in order. Output keeps chunk order."""
    order = sorted(parts, key=lambda p: (p.chunk_index not in matched, p.chunk_index != parts[0].chunk_index,
                                         p.chunk_index))
    kept: list[KnowledgeDocument] = []
    used = RECORD_OVERHEAD_TOKENS
    for p in order:
        cost = _part_tokens(p)
        if used + cost > room and kept:
            continue  # a smaller later chunk may still fit
        kept.append(p)
        used += cost
    return sorted(kept, key=lambda p: p.chunk_index)


def assemble_records(selected: list[SearchHit], chunks_by_parent: dict[str, list[KnowledgeDocument]],
                     budget: int, ceiling: int,
                     pinned_ids: list[str] | None = None) -> tuple[list[SearchHit], AssemblyReport]:
    """Merge selected chunks into whole records and fit them to a dynamic token budget.

    - One hit per record (parent_id), in the order its best chunk was selected; `parts` holds every chunk
      of the record in chunk_index order (fetched siblings plus the selected chunks themselves).
    - Required records (pinned ids, and the top-ranked record) always go in whole. If they need more than
      `budget`, the budget grows to fit them, never past `ceiling`.
    - Other records go in only whole and only while they fit the effective budget; records are never cut
      to make room. A single record larger than the remaining ceiling is trimmed (see `_trim`).
    """
    pinned = {p.upper() for p in (pinned_ids or [])}
    groups: dict[str, list[SearchHit]] = {}
    for h in selected:
        groups.setdefault(h.doc.parent_id, []).append(h)

    records: list[tuple[SearchHit, list[KnowledgeDocument], set[int]]] = []
    for parent, hits in groups.items():
        by_id = {d.chunk_id: d for d in chunks_by_parent.get(parent, [])}
        for h in hits:  # selected chunks always count, even if the sibling fetch missed them
            by_id.setdefault(h.doc.chunk_id, h.doc)
        parts = sorted(by_id.values(), key=lambda d: d.chunk_index)
        records.append((hits[0], parts, {h.doc.chunk_index for h in hits}))

    def required(i: int, hit: SearchHit) -> bool:
        return i == 0 or bool(hit.doc.record_id and hit.doc.record_id.upper() in pinned)

    need = sum(record_tokens(parts) for i, (hit, parts, _) in enumerate(records) if required(i, hit))
    report = AssemblyReport(budget=min(ceiling, max(budget, need)))
    report.grew = report.budget > budget

    chosen: dict[int, SearchHit] = {}
    # Required records first (they may consume the grown budget), then the rest in rank order.
    order = sorted(range(len(records)), key=lambda i: not required(i, records[i][0]))
    for i in order:
        hit, parts, matched = records[i]
        cost = record_tokens(parts)
        if report.tokens + cost <= report.budget:
            kept = parts
        elif required(i, hit):
            room = ceiling - report.tokens
            if room <= RECORD_OVERHEAD_TOKENS and chosen:
                report.dropped.append(hit.doc.parent_id)
                continue
            kept = _trim(parts, matched, max(room, RECORD_OVERHEAD_TOKENS))
            report.trimmed.append(hit.citation_title)
            report.budget = ceiling
        else:
            report.dropped.append(hit.doc.parent_id)
            continue
        report.tokens += record_tokens(kept)
        report.parts += len(kept)
        chosen[i] = hit.model_copy(update={"parts": kept, "omitted_parts": len(parts) - len(kept)})
    return [chosen[i] for i in sorted(chosen)], report
