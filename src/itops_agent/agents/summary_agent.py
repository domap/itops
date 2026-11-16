"""Summary Agent: writes the engineer-facing answer from the evidence and the Support Agent's brief.

Evidence is passed as `search_result` blocks with citations enabled, so Claude
returns text blocks carrying `search_result_location` citations that point at
the exact passage used. We render those as [n] markers and a Sources list.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from itops_agent.agents.llm import LLM, UsageMeter
from itops_agent.agents.personas import SUMMARY_AGENT, SUMMARY_RETRY_NOTE
from itops_agent.config import Settings
from itops_agent.models import Citation, SearchHit
from itops_agent.tools.knowledge_tools import render_search_result


@dataclass
class AnswerSegment:
    text: str
    citation_indexes: list[int] = field(default_factory=list)  # 1-based source numbers


@dataclass
class DraftAnswer:
    segments: list[AnswerSegment]
    citations: list[Citation]
    stop_reason: str

    @property
    def markdown(self) -> str:
        parts = []
        for seg in self.segments:
            marker = "".join(f"[{i}]" for i in sorted(set(seg.citation_indexes)))
            text = seg.text
            if marker:
                # put the marker before trailing whitespace/newlines so lists stay intact
                stripped = text.rstrip()
                text = f"{stripped}{marker}{text[len(stripped):]}"
            parts.append(text)
        return "".join(parts).strip()


def _source_index(citation: Any, evidence: list[SearchHit]) -> int | None:
    idx = getattr(citation, "search_result_index", None)
    if isinstance(idx, int) and 0 <= idx < len(evidence):
        return idx
    source = getattr(citation, "source", None)
    for i, hit in enumerate(evidence):
        if hit.citation_source == source:
            return i
    return None


def parse_response(content: list[Any], evidence: list[SearchHit], stop_reason: str) -> DraftAnswer:
    segments: list[AnswerSegment] = []
    citations: list[Citation] = []
    for block in content:
        if getattr(block, "type", None) != "text":
            continue
        seg = AnswerSegment(text=block.text)
        for c in getattr(block, "citations", None) or []:
            i = _source_index(c, evidence)
            if i is None:
                continue
            hit = evidence[i]
            seg.citation_indexes.append(i + 1)
            citations.append(Citation(
                index=i + 1, title=hit.citation_title, source=hit.citation_source,
                cited_text=getattr(c, "cited_text", "")[:500], doc_type=hit.doc.doc_type,
                record_id=hit.doc.record_id, updated_at=hit.doc.updated_at))
        segments.append(seg)
    return DraftAnswer(segments=segments, citations=citations, stop_reason=stop_reason)


class SummaryAgent:
    persona = SUMMARY_AGENT

    def __init__(self, settings: Settings, llm: LLM) -> None:
        self.s = settings
        self.llm = llm
        self.system = self.persona.system_prompt()

    def run(self, question: str, evidence: list[SearchHit], support_brief: str, notes: list[str],
            usage: UsageMeter, retry_problems: list[str] | None = None) -> DraftAnswer:
        content: list[dict[str, Any]] = [render_search_result(h, self.s.redact_pii)[0] for h in evidence]
        context_lines = [f"<question>\n{question}\n</question>"]
        if support_brief:
            context_lines.append(f"<support_agent_brief>\n{support_brief}\n</support_agent_brief>")
        if notes:
            context_lines.append("<search_notes>\n" + "\n".join(f"- {n}" for n in notes) + "\n</search_notes>")
        content.append({"type": "text", "text": "\n".join(context_lines)})
        if retry_problems:
            # Appended after the evidence so the cached prefix stays intact. Sent as user text rather
            # than a mid-conversation system message, which older models on Bedrock reject.
            note = SUMMARY_RETRY_NOTE.format(problems="; ".join(retry_problems))
            content.append({"type": "text", "text": f"<grounding_check_failed>\n{note}\n</grounding_check_failed>"})

        messages: list[dict[str, Any]] = [{"role": "user", "content": content}]

        response = self.llm.create(
            model=self.s.summary_model,
            max_tokens=self.s.llm_max_tokens,
            system=[{"type": "text", "text": self.system, "cache_control": {"type": "ephemeral"}}],
            output_config={"effort": self.s.summary_effort},
            messages=messages,
        )
        usage.add(getattr(response, "usage", None))
        return parse_response(response.content, evidence, response.stop_reason or "end_turn")
