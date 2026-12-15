"""Support Agent: understands the question, gathers and triages evidence, then hands a brief to the Summary Agent.

First step, `understand` (AD-21): a deterministic gate (`route_intent`) keeps literal questions on the
regex analysis; only non-literal ones go to the intent classifier. A vague or out-of-scope result
returns early in the handoff, before any Opus call.

Claude (persona SUPPORT_AGENT) chooses which skills/tools to use; we execute
them. It is a manual loop rather than the SDK tool runner because tool results
are `search_result` blocks we also keep in the EvidenceStore, and we need a
hard iteration cap for latency.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from itops_agent.agents.intent_classifier import IntentClassifier
from itops_agent.agents.llm import LLM, UsageMeter
from itops_agent.agents.personas import SUPPORT_AGENT, Persona
from itops_agent.config import Settings
from itops_agent.models import AgentStep, Intent, QueryAnalysis
from itops_agent.observability.logging import get_logger
from itops_agent.retrieval.ivanti import extract_refs
from itops_agent.retrieval.query_analyzer import DEFAULT_CLARIFICATION, merge_classification, route_intent
from itops_agent.tools.knowledge_tools import TOOL_DEFINITIONS, KnowledgeTools

log = get_logger(__name__)

HANDOFF_TOOL = "handoff_to_summary_agent"
MAX_CLARIFICATION_OPTIONS = 4
MAX_CLARIFICATION_OPTION_CHARS = 80
MAX_CLARIFICATION_QUESTION_CHARS = 400  # longer is an answer in disguise: it would bypass grounding
REPLY_NOTE = ("This question is the engineer's reply to your clarifying question (original question plus the "
              "detail they chose). Do not ask again: answer from the evidence, or hand off with "
              "clarification_question '' and say in gaps what is missing.")
SEARCH_FIRST = ("Not handed off: search first. You have not run any search and no record was fetched, so there "
                "is nothing to base a question on. Search with the tools, then hand off; ask a clarifying "
                "question only if the results are ambiguous or nothing relevant comes back.")

HANDOFF_DEFINITION: dict[str, Any] = {
    "name": HANDOFF_TOOL,
    "description": "Finish your work: hand the triage brief to the Summary Agent. Call exactly once, last.",
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "findings": {
                "type": "array",
                "description": "Key facts found, each tied to the record ids / SOP titles it comes from.",
                "items": {
                    "type": "object",
                    "properties": {
                        "statement": {"type": "string"},
                        "sources": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["statement", "sources"],
                    "additionalProperties": False,
                },
            },
            "likely_cause": {"type": "string", "description": "Most likely cause per the evidence; '' if unknown."},
            "recommended_sops": {"type": "array", "items": {"type": "string"},
                                 "description": "Titles of SOPs to follow, from the results."},
            "gaps": {"type": "array", "items": {"type": "string"},
                     "description": "What the engineer asked that the evidence does not cover."},
            "evidence_sufficient": {"type": "boolean"},
            "clarification_question": {
                "type": "string",
                "description": "Only when you cannot answer without guessing: one short question back to the "
                               f"engineer (at most {MAX_CLARIFICATION_QUESTION_CHARS} characters) naming the "
                               "candidates or the missing detail. '' when not needed."},
            "clarification_options": {
                "type": "array", "items": {"type": "string"},
                "description": f"Up to {MAX_CLARIFICATION_OPTIONS} concrete answers the engineer can send as-is "
                               f"(at most {MAX_CLARIFICATION_OPTION_CHARS} characters each, e.g. a record id "
                               "with a short title). [] when none or when free text is needed."},
        },
        "required": ["findings", "likely_cause", "recommended_sops", "gaps", "evidence_sufficient",
                     "clarification_question", "clarification_options"],
        "additionalProperties": False,
    },
}


@dataclass
class SupportHandoff:
    """What the Support Agent passes to the Summary Agent."""

    findings: list[dict[str, Any]] = field(default_factory=list)
    likely_cause: str = ""
    recommended_sops: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    evidence_sufficient: bool = False
    clarification_question: str = ""  # '' = the agent can answer; else ask this instead of summarising
    clarification_options: list[str] = field(default_factory=list)
    clarification_replaced: bool = False  # the agent's question named an unretrieved record: default used
    clarification_replaced_reason: str = ""  # "unknown_ids" / "too_long" when clarification_replaced
    free_text: str = ""            # used only if the agent stopped without calling the handoff tool
    dropped_findings: int = 0      # findings removed because they named records that were never retrieved
    iterations: int = 0
    stopped_reason: str = ""       # also "out_of_scope" / "needs_clarification" (early outcomes, no Opus call)
    analysis: QueryAnalysis | None = None  # the merged analysis the agent worked from

    def render(self) -> str:
        if not (self.findings or self.likely_cause or self.recommended_sops or self.gaps):
            return self.free_text
        lines = [f"- {f['statement']} (sources: {', '.join(f['sources'])})" for f in self.findings]
        if self.likely_cause:
            lines.append(f"Likely cause: {self.likely_cause}")
        if self.recommended_sops:
            lines.append("SOPs to follow: " + "; ".join(self.recommended_sops))
        if self.gaps:
            lines.append("Gaps: " + "; ".join(self.gaps))
        lines.append(f"Support Agent judges evidence sufficient: {'yes' if self.evidence_sufficient else 'no'}")
        return "\n".join(lines)


def tools_for(persona: Persona) -> list[dict[str, Any]]:
    """Tool definitions granted by the persona's skills (stable order, so caching works)."""
    by_name = {t["name"]: t for t in [*TOOL_DEFINITIONS, HANDOFF_DEFINITION]}
    missing = [n for n in persona.tool_names if n not in by_name]
    if missing:
        raise ValueError(f"{persona.name} skills reference undefined tools: {missing}")
    return [by_name[n] for n in persona.tool_names]


def _analysis_block(analysis: QueryAnalysis) -> str:
    f = analysis.filters
    hints: dict[str, Any] = {
        "intent": analysis.intent.value,
        "record_ids": analysis.record_ids,
        "record_numbers": analysis.record_numbers,
        "suggested_doc_types": [d.value for d in f.doc_types],
        "statuses": f.statuses,
        "priorities": f.priorities,
        "updated_after": f.updated_after.date().isoformat() if f.updated_after else None,
        "acronym_expansions": analysis.expansions,
    }
    if analysis.intent_source == "llm":
        # Classifier hints guide the agent; they never restrict which tools it may call.
        extra: dict[str, Any] = {
            "secondary_intents": [i.value for i in analysis.secondary_intents],
            "service": analysis.service,
            "symptom": analysis.symptom,
            "suggested_skills": analysis.suggested_skills,
            "intent_source": analysis.intent_source,
        }
        hints.update({k: v for k, v in extra.items() if v not in (None, "", [])})
        hints["in_scope"] = analysis.in_scope
    return f"<query_analysis>\n{json.dumps(hints, sort_keys=True)}\n</query_analysis>"


class SupportAgent:
    persona = SUPPORT_AGENT

    def __init__(self, settings: Settings, llm: LLM, intent_llm: LLM | None = None) -> None:
        self.s = settings
        self.llm = llm
        self.intent_classifier = IntentClassifier(settings, intent_llm or llm)
        self.system = self.persona.system_prompt()
        self.tools = tools_for(self.persona)

    def understand(self, question: str, analysis: QueryAnalysis, usage: UsageMeter,
                   trace: list[AgentStep]) -> QueryAnalysis:
        """Deterministic gate first; the intent classifier only for non-literal questions (AD-21)."""
        if not self.s.intent_classifier_enabled:
            return analysis
        route = route_intent(analysis)
        trace.append(AgentStep(agent=self.persona.name, skill="query-understanding", action="route_intent",
                               detail=f"route={route.route} reason={route.reason}"))
        if route.route == "rules":
            return analysis
        cls = self.intent_classifier.classify(question, usage)
        if cls is None:
            trace.append(AgentStep(agent=self.persona.name, skill="query-understanding", action="classify_intent",
                                   detail="fallback=rules", error=True))
            return analysis
        merged = merge_classification(analysis, cls)
        if merged.needs_clarification:
            log.info("clarification_route", route=route.route, reason=route.reason)
        secondary = ",".join(i.value for i in merged.secondary_intents)
        trace.append(AgentStep(agent=self.persona.name, skill="query-understanding", action="classify_intent",
                               detail=f"source=llm primary={merged.intent.value} secondary=[{secondary}]"))
        return merged

    def _seed(self, analysis: QueryAnalysis, tools: KnowledgeTools, trace: list[AgentStep]) -> list[dict[str, Any]]:
        """Deterministic first step: named tickets are always fetched, no model judgement needed."""
        refs = [*analysis.record_ids, *analysis.record_numbers]
        if not refs:
            return []
        content, is_error = tools.execute("get_ticket_by_id", {"record_ids": refs})
        hits = len(content) if isinstance(content, list) else 0
        trace.append(AgentStep(agent=self.persona.name, skill="ticket-lookup", action="get_ticket_by_id",
                               detail=f"pre-fetched {', '.join(refs)}", results=hits))
        return content if isinstance(content, list) and not is_error else []

    def _accept_handoff(self, raw: dict[str, Any], tools: KnowledgeTools) -> SupportHandoff:
        known_ids = tools.store.known_record_ids()
        known_nums = tools.store.known_record_numbers()

        def unknown(text: str) -> bool:
            refs = extract_refs(text)
            return bool(set(refs.ids) - known_ids or set(refs.numbers) - known_nums)

        handoff = SupportHandoff(
            likely_cause=raw.get("likely_cause", ""), recommended_sops=list(raw.get("recommended_sops", [])),
            gaps=list(raw.get("gaps", [])), evidence_sufficient=bool(raw.get("evidence_sufficient")))
        for finding in raw.get("findings", []):
            text = f"{finding.get('statement', '')} {' '.join(finding.get('sources', []))}"
            if unknown(text):
                handoff.dropped_findings += 1  # names a record nobody retrieved: never pass it on
                continue
            handoff.findings.append(finding)
        if unknown(handoff.likely_cause):
            handoff.likely_cause = ""
            handoff.dropped_findings += 1
        question = str(raw.get("clarification_question") or "").strip()
        unknown_refs = extract_refs(question)
        unknown_ids = sorted({*(set(unknown_refs.ids) - known_ids),
                              *(f"#{n}" for n in set(unknown_refs.numbers) - known_nums)})
        if question and (unknown_ids or len(question) > MAX_CLARIFICATION_QUESTION_CHARS):
            # Same rule as findings: never ask about a record nobody retrieved; an over-long "question" is an
            # ungrounded answer in disguise. Options would no longer fit the default question.
            handoff.clarification_question, handoff.clarification_replaced = DEFAULT_CLARIFICATION, True
            handoff.clarification_replaced_reason = "unknown_ids" if unknown_ids else "too_long"
            log.info("clarification_replaced", reason=handoff.clarification_replaced_reason, ids=unknown_ids,
                     question_chars=len(question))
        elif question:
            handoff.clarification_question = question
            options: list[str] = []
            for opt in raw.get("clarification_options") or []:
                opt = str(opt).strip()
                if (opt and len(opt) <= MAX_CLARIFICATION_OPTION_CHARS and not unknown(opt)
                        and opt.casefold() not in {o.casefold() for o in options}):  # keep the first spelling
                    options.append(opt)
            handoff.clarification_options = options[:MAX_CLARIFICATION_OPTIONS]
        return handoff

    def run(self, question: str, analysis: QueryAnalysis, tools: KnowledgeTools,
            usage: UsageMeter, trace: list[AgentStep], clarification_reply: bool = False) -> SupportHandoff:
        """`clarification_reply`: the question answers an earlier clarification, so never stop to ask again."""
        analysis = self.understand(question, analysis, usage, trace)
        has_refs = bool(analysis.record_ids or analysis.record_numbers)
        early = ""
        if not analysis.in_scope and not has_refs and analysis.rules_intent == Intent.GENERAL:
            early = "out_of_scope"
        elif analysis.needs_clarification and not clarification_reply:
            early = "needs_clarification"
        if early:
            log.info("support_agent_done", iterations=0, stopped=early, evidence=len(tools.store.hits),
                     dropped_findings=0)
            return SupportHandoff(stopped_reason=early, analysis=analysis)

        seeded = self._seed(analysis, tools, trace)
        user_content: list[dict[str, Any]] = [
            {"type": "text", "text": f"<question>\n{question}\n</question>"},
            {"type": "text", "text": _analysis_block(analysis)},
        ]
        if clarification_reply:
            user_content.append({"type": "text",
                                 "text": f"<clarification_reply>\n{REPLY_NOTE}\n</clarification_reply>"})
        if seeded:
            user_content.append({"type": "text", "text": "Records already fetched for the ticket ids mentioned:"})
            user_content.extend(seeded)
        messages: list[dict[str, Any]] = [{"role": "user", "content": user_content}]

        handoff: SupportHandoff | None = None
        stopped, free_text = "max_iterations", ""
        iteration = 0
        searched = bool(seeded)  # a work tool ran or a named record was pre-fetched
        rejected_ask = False     # a clarification before any search is rejected once
        while iteration < self.s.max_agent_iterations and handoff is None:
            iteration += 1
            response = self.llm.create(
                model=self.s.support_model,
                max_tokens=self.s.llm_max_tokens,
                system=self.system,
                tools=self.tools,
                tool_choice={"type": "auto"},
                output_config={"effort": self.s.support_effort},
                cache_control={"type": "ephemeral"},
                messages=messages,
            )
            usage.add(getattr(response, "usage", None))
            stop = response.stop_reason
            if stop == "refusal":
                stopped = "refusal"
                break
            if stop == "pause_turn":
                messages.append({"role": "assistant", "content": response.content})
                continue
            tool_uses = [b for b in response.content if b.type == "tool_use"]
            if stop != "tool_use" or not tool_uses:
                free_text = "\n".join(b.text for b in response.content if b.type == "text").strip()
                stopped = stop or "end_turn"
                break

            messages.append({"role": "assistant", "content": response.content})
            work = [b for b in tool_uses if b.name != HANDOFF_TOOL]
            searched = searched or bool(work)
            with ThreadPoolExecutor(max_workers=max(1, min(4, len(work)))) as pool:
                results = dict(zip([b.id for b in work],
                                   pool.map(lambda b: tools.execute(b.name, dict(b.input)), work), strict=True))
            tool_results = []
            for block in tool_uses:
                if block.name == HANDOFF_TOOL:
                    asks = bool(str(dict(block.input).get("clarification_question") or "").strip())
                    if asks and not searched and not rejected_ask:
                        # Search before asking: a question with no evidence behind it is a guess at what to ask.
                        rejected_ask = True
                        trace.append(AgentStep(agent=self.persona.name, skill="handoff", action=HANDOFF_TOOL,
                                               detail="rejected: clarification before any search", error=True))
                        log.info("clarification_rejected", reason="no_search", iteration=iteration)
                        tool_results.append({"type": "tool_result", "tool_use_id": block.id,
                                             "content": SEARCH_FIRST, "is_error": True})
                        continue
                    handoff = self._accept_handoff(dict(block.input), tools)
                    stopped = "handoff"
                    trace.append(AgentStep(agent=self.persona.name, skill="handoff", action=HANDOFF_TOOL,
                                           detail=f"{len(handoff.findings)} findings, "
                                                  f"sufficient={handoff.evidence_sufficient}, "
                                                  f"clarify={'yes' if handoff.clarification_question else 'no'}"))
                    tool_results.append({"type": "tool_result", "tool_use_id": block.id,
                                         "content": "Handed off to the Summary Agent."})
                    continue
                content, is_error = results[block.id]
                hits = len(content) if isinstance(content, list) else 0
                trace.append(AgentStep(agent=self.persona.name, skill=self.persona.skill_for_tool(block.name),
                                       action=block.name, detail=json.dumps(dict(block.input), sort_keys=True)[:300],
                                       results=hits, error=is_error))
                log.info("tool_call", tool=block.name, is_error=is_error, results=hits)
                tool_results.append({"type": "tool_result", "tool_use_id": block.id,
                                     "content": content, "is_error": is_error})
            # All results for one assistant turn go back in ONE user message.
            messages.append({"role": "user", "content": tool_results})

        handoff = handoff or SupportHandoff(free_text=free_text)
        handoff.iterations, handoff.stopped_reason, handoff.analysis = iteration, stopped, analysis
        log.info("support_agent_done", iterations=iteration, stopped=stopped, evidence=len(tools.store.hits),
                 dropped_findings=handoff.dropped_findings)
        return handoff
