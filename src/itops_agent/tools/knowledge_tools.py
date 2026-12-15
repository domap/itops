"""Tools the Support Agent can call. Each returns `search_result` content blocks
(citations enabled) and records every hit in a shared EvidenceStore so the
Summary Agent and Grounding Verifier work from exactly what was retrieved.

All schemas are `strict` (additionalProperties: false, every field required);
"empty" values (``[]``, ``0``, ``""``) mean "no constraint".
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from itops_agent.guardrails.sanitize import sanitize_evidence
from itops_agent.models import DocType, KnowledgeDocument, SearchFilters, SearchHit, SourceSystem
from itops_agent.retrieval.ivanti import CHANGE_STATUSES, INCIDENT_STATUSES, extract_record_ids, parse_one
from itops_agent.retrieval.search import HybridSearcher

MAX_BODY_CHARS = 3500

# No minimum/maximum here: some Claude models on Bedrock reject numeric bounds in tool schemas.
# The range is stated in the description and enforced in _since().
MAX_DAYS = 3650
_DAYS = {"type": "integer",
         "description": f"Only records updated within this many days (0-{MAX_DAYS}). 0 = no time limit."}
_QUERY = {"type": "string", "minLength": 2,
          "description": "Natural-language search text: symptoms, error messages, service/application names, keywords."}


def _str_list(desc: str, enum: list[str] | None = None) -> dict[str, Any]:
    items: dict[str, Any] = {"type": "string"}
    if enum:
        items["enum"] = enum
    return {"type": "array", "items": items, "description": desc}


def _tool(name: str, description: str, props: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "strict": True,
        "input_schema": {"type": "object", "properties": props, "required": list(props),
                         "additionalProperties": False},
    }


_REF = ("Ivanti record references, e.g. ['INC-10234', 'incident 10234', 'CHG-3301', 'problem 512']. "
        "A bare number like '10234' searches every record type.")

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    _tool("get_ticket_by_id",
          "Fetch Ivanti records (incidents, problems, change requests) by their number. "
          "Always use this first when the engineer mentions a ticket number.",
          {"record_ids": _str_list(_REF)}),
    _tool("search_incidents",
          "Search past and current Ivanti incidents for similar symptoms, error messages, affected "
          "services/applications and how they were resolved.",
          {"query": _QUERY,
           "statuses": _str_list("Ivanti incident statuses to include; [] = any. Resolved and closed "
                                 "incidents hold the fixes.", INCIDENT_STATUSES),
           "priorities": _str_list("Priorities 1-5; [] = any.", ["1", "2", "3", "4", "5"]),
           "updated_within_days": _DAYS}),
    _tool("search_problems",
          "Search Ivanti problem records for root causes, known errors and workarounds.",
          {"query": _QUERY,
           "known_errors_only": {"type": "boolean", "description": "Only problems flagged as known errors."},
           "updated_within_days": _DAYS}),
    _tool("search_change_requests",
          "Search Ivanti change requests to correlate incidents with recent deployments, patches or config "
          "changes. Put the affected service/application name in the query.",
          {"query": _QUERY,
           "statuses": _str_list("Ivanti change statuses; [] = any.", CHANGE_STATUSES),
           "updated_within_days": _DAYS}),
    _tool("search_sops",
          "Search standard operating procedures / runbooks in Confluence and SharePoint.",
          {"query": _QUERY,
           "source_systems": _str_list("Limit to these systems; [] = both.", ["confluence", "sharepoint"])}),
    _tool("search_knowledge_base",
          "Broad hybrid search across every source (Ivanti, Confluence, SharePoint). Use when the right "
          "record type is unclear or a narrower search returned nothing.",
          {"query": _QUERY,
           "doc_types": _str_list("Restrict to these record types; [] = all.",
                                  ["incident", "problem", "change", "sop"]),
           "updated_within_days": _DAYS}),
    _tool("find_related_records",
          "Find Ivanti records linked to a ticket (the problem behind an incident, the change that fixed a "
          "problem, other incidents of the same problem).",
          {"record_id": {"type": "string", "description": "One reference, e.g. 'PRB-512' or 'incident 10234'."}}),
]


NOT_FOUND_NOTE = "Not found in the index: "  # get_ticket_by_id; the Orchestrator reads it back

@dataclass
class EvidenceStore:
    """Every hit any tool returned in this request, keyed by chunk id."""

    hits: dict[str, SearchHit] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    injection_flags: int = 0
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    # Sibling chunks loaded when evidence was expanded to whole records. Not ranked; they only widen the
    # set of record ids the Grounding Verifier accepts (ids mentioned in later parts of a record).
    context_docs: list[KnowledgeDocument] = field(default_factory=list)

    def add_context(self, docs: list[KnowledgeDocument]) -> None:
        self.context_docs.extend(docs)

    def add(self, hits: list[SearchHit]) -> None:
        for h in hits:
            existing = self.hits.get(h.doc.chunk_id)
            # Same key as ranked(), so an exact-id copy (relevance 1.0) is never replaced
            # by a search copy that only has a higher fused score.
            if existing is None or h.rank_key > existing.rank_key:
                self.hits[h.doc.chunk_id] = h

    def ranked(self) -> list[SearchHit]:
        return sorted(self.hits.values(), key=lambda h: h.rank_key, reverse=True)

    def known_record_ids(self) -> set[str]:
        ids: set[str] = set()
        for h in self.hits.values():
            if h.doc.record_id:
                ids.add(h.doc.record_id.upper())
            ids.update(r.upper() for r in h.doc.related_ids)
            ids.update(extract_record_ids(h.doc.body))
        for d in self.context_docs:
            if d.record_id:
                ids.add(d.record_id.upper())
            ids.update(r.upper() for r in d.related_ids)
            ids.update(extract_record_ids(d.body))
        return ids

    def known_record_numbers(self) -> set[str]:
        nums = {i.split("-", 1)[1] for i in self.known_record_ids()}
        nums.update(h.doc.record_number for h in self.hits.values() if h.doc.record_number)
        return nums


def render_search_result(hit: SearchHit, redact_pii: bool = True) -> tuple[dict[str, Any], bool]:
    """Turn a hit into an Anthropic `search_result` block. Returns (block, injection_flagged)."""
    d = hit.doc
    meta = [f"Source system: {d.source_system.value}", f"Record type: {d.doc_type.value}"]
    if d.record_id:
        meta.append(f"Record id: {d.record_id}")
    for label, value in (("Status", d.status), ("Priority", d.priority), ("Service", d.service),
                         ("Category", d.category), ("Owner team", d.owner_team), ("Section", d.breadcrumb),
                         ("Version", d.version)):
        if value:
            meta.append(f"{label}: {value}")
    if d.known_error:
        meta.append("Known error: yes")
    if d.updated_at:
        meta.append(f"Last updated: {d.updated_at.date().isoformat()}")
    if d.related_ids:
        meta.append(f"Linked records: {', '.join(d.related_ids)}")
    if hit.stale:
        meta.append("WARNING: this SOP has not been updated in over a year - verify before use.")

    texts: list[str] = []
    flagged = False
    if hit.parts:
        # Whole record (already sized by the evidence token budget): every chunk, untruncated, in order.
        total = len(hit.parts) + hit.omitted_parts
        meta.append(f"Record parts: {len(hit.parts)} of {total}"
                    + (" (some parts omitted to fit the context limit)" if hit.omitted_parts else " (complete)"))
        for p in hit.parts:
            clean = sanitize_evidence(p.body, redact_pii=redact_pii)
            flagged |= clean.injection_flagged
            texts.append(f"[Part {p.chunk_index + 1} of {total}]\n{clean.text}" if total > 1 else clean.text)
    else:
        body = d.body if len(d.body) <= MAX_BODY_CHARS else d.body[:MAX_BODY_CHARS] + " …[truncated]"
        clean = sanitize_evidence(body, redact_pii=redact_pii)
        flagged = clean.injection_flagged
        texts.append(clean.text)
    block = {
        "type": "search_result",
        "source": hit.citation_source,
        "title": hit.citation_title,
        "content": [{"type": "text", "text": "\n".join(meta)}, *({"type": "text", "text": t} for t in texts)],
        "citations": {"enabled": True},
    }
    return block, flagged


def _since(days: int) -> datetime | None:
    return datetime.now(UTC) - timedelta(days=min(days, MAX_DAYS)) if days and days > 0 else None


class KnowledgeTools:
    def __init__(self, searcher: HybridSearcher, store: EvidenceStore,
                 expansions: list[str] | None = None, redact_pii: bool = True) -> None:
        self.searcher = searcher
        self.store = store
        self.expansions = expansions or []
        self.redact_pii = redact_pii
        self._handlers: dict[str, Callable[[dict[str, Any]], list[SearchHit]]] = {
            "get_ticket_by_id": self._get_ticket_by_id,
            "search_incidents": self._search_incidents,
            "search_problems": self._search_problems,
            "search_change_requests": self._search_changes,
            "search_sops": self._search_sops,
            "search_knowledge_base": self._search_kb,
            "find_related_records": self._find_related,
        }

    # --- dispatch ---
    def execute(self, name: str, tool_input: dict[str, Any]) -> tuple[list[dict[str, Any]] | str, bool]:
        """Returns (tool_result content, is_error)."""
        handler = self._handlers.get(name)
        if handler is None:
            return f"Unknown tool '{name}'.", True
        try:
            hits = handler(tool_input)
        except ValueError as exc:
            return f"Invalid input: {exc}", True
        except Exception as exc:  # backend failures go back to the model as tool errors
            self.store.tool_calls.append({"tool": name, "input": tool_input, "error": str(exc)})
            return f"Search backend error: {exc}. Try again or use a different tool.", True

        self.store.tool_calls.append({"tool": name, "input": tool_input, "hits": len(hits)})
        if not hits:
            return (f"No matching records found for {json.dumps(tool_input, sort_keys=True)}. "
                    "Do not guess - try different keywords, a broader tool, or report that nothing was found."), False
        self.store.add(hits)
        blocks = []
        for h in hits:
            block, flagged = render_search_result(h, self.redact_pii)
            self.store.injection_flags += int(flagged)
            blocks.append(block)
        return blocks, False

    # --- handlers ---
    def _get_ticket_by_id(self, inp: dict[str, Any]) -> list[SearchHit]:
        ids, numbers = [], []
        for raw in inp["record_ids"]:
            rid, num = parse_one(raw)
            if rid:
                ids.append(rid)
            elif num:
                numbers.append(num)
        if not ids and not numbers:
            raise ValueError("record_ids must be Ivanti references like 'INC-10234', 'incident 10234' or '10234'")
        hits = self.searcher.get_records(ids, numbers)
        found_ids = {h.doc.record_id for h in hits}
        found_nums = {h.doc.record_number for h in hits}
        missing = [i for i in ids if i not in found_ids] + [f"#{n}" for n in numbers if n not in found_nums]
        if missing:
            note = f"{NOT_FOUND_NOTE}{', '.join(missing)}"
            if note not in self.store.notes:
                self.store.notes.append(note)
        return hits

    def _run(self, query: str, filters: SearchFilters) -> list[SearchHit]:
        hits, notes = self.searcher.search(query, filters, self.expansions)
        self.store.notes.extend(n for n in notes if n not in self.store.notes)
        return hits

    def _search_incidents(self, inp: dict[str, Any]) -> list[SearchHit]:
        return self._run(inp["query"], SearchFilters(
            doc_types=[DocType.INCIDENT], statuses=inp["statuses"], priorities=inp["priorities"],
            updated_after=_since(inp["updated_within_days"])))

    def _search_problems(self, inp: dict[str, Any]) -> list[SearchHit]:
        return self._run(inp["query"], SearchFilters(
            doc_types=[DocType.PROBLEM], known_error=True if inp["known_errors_only"] else None,
            updated_after=_since(inp["updated_within_days"])))

    def _search_changes(self, inp: dict[str, Any]) -> list[SearchHit]:
        return self._run(inp["query"], SearchFilters(
            doc_types=[DocType.CHANGE], statuses=inp["statuses"],
            updated_after=_since(inp["updated_within_days"])))

    def _search_sops(self, inp: dict[str, Any]) -> list[SearchHit]:
        return self._run(inp["query"], SearchFilters(
            doc_types=[DocType.SOP], source_systems=[SourceSystem(s) for s in inp["source_systems"]]))

    def _search_kb(self, inp: dict[str, Any]) -> list[SearchHit]:
        return self._run(inp["query"], SearchFilters(
            doc_types=[DocType(t) for t in inp["doc_types"]], updated_after=_since(inp["updated_within_days"])))

    def _find_related(self, inp: dict[str, Any]) -> list[SearchHit]:
        rid, num = parse_one(inp["record_id"])
        if not rid and num:
            hits = self.searcher.get_records([], [num])
            rid = hits[0].doc.record_id if hits else None
        if not rid:
            raise ValueError("record_id must be an Ivanti reference like 'PRB-512' or 'incident 10234'")
        return self.searcher.find_related(rid)
