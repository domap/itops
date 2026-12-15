"""Orchestrator: plain code that coordinates the agents and replies to the caller.

  guardrails -> query analysis (regex) -> regex clarification?
  -> Support Agent  understand: deterministic intent gate, the intent classifier only for non-literal
                    questions (AD-21); a vague or out-of-scope result returns early in the handoff
                    (skills: ticket-lookup, incident-triage, change-correlation, sop-lookup, ...)
       gathers + triages evidence, hands off a brief
  -> evidence selection -> Support Agent asked a clarifying question? (no Summary Agent call)
     (a reply to a clarification skips the pre-search checks and is never asked again: one round,
     then "not found")
  -> Summary Agent  (skills: grounded-summary, step-extraction, record-linking, gap-reporting)
       writes the cited answer from the evidence + brief
  -> Grounding Verifier (one corrective retry) -> output guardrail -> response

Every exit path returns an AgentAnswer with an explicit status and a trace of
which agent did what, so the caller always gets either a verified, cited answer
or an honest "not enough evidence" with the best sources found.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable

import structlog

from itops_agent.agents.llm import LLM, LLMError, UsageMeter
from itops_agent.agents.summary_agent import DraftAnswer, SummaryAgent
from itops_agent.agents.support_agent import SupportAgent, SupportHandoff
from itops_agent.config import Settings
from itops_agent.grounding.verifier import verify
from itops_agent.guardrails.bedrock_guardrail import ContentGuard, NoopGuard
from itops_agent.guardrails.sanitize import redact, validate_question
from itops_agent.models import (
    AgentAnswer,
    AgentStep,
    AnswerStatus,
    Citation,
    GroundingReport,
    QueryAnalysis,
    SearchHit,
    UserContext,
)
from itops_agent.observability.logging import get_logger, timed
from itops_agent.retrieval.context import assemble_records, select_evidence
from itops_agent.retrieval.ivanti import extract_refs
from itops_agent.retrieval.query_analyzer import DEFAULT_CLARIFICATION, analyze_query
from itops_agent.retrieval.search import HybridSearcher
from itops_agent.tools.knowledge_tools import NOT_FOUND_NOTE, EvidenceStore, KnowledgeTools

log = get_logger(__name__)
ORCHESTRATOR = "Orchestrator"
REFUSED_MSG = "This request can't be processed by the assistant."
OUT_OF_SCOPE_MSG = ("That looks outside IT operations, so I didn't search Ivanti, Confluence or SharePoint. "
                    "If it is an IT issue, add the affected service, the error message or a ticket number.")
NO_MATCH_CLARIFICATION = ("I searched but found no records that match this question. Could you narrow it down - "
                          "for example the specific service, configuration item or host, the error message, "
                          "a time period, or an Ivanti ticket number?")
NOT_FOUND_AFTER_REPLY = ("Even with that detail, I found no matching records in Ivanti, Confluence or SharePoint, "
                         "so I'm not guessing an answer. You could try:\n"
                         "- the exact error message or the affected service, application or host\n"
                         "- an Ivanti ticket number (INC-, PRB- or CHG-)\n"
                         "- a new question phrased in different words")


def _sources_markdown(hits: list[SearchHit]) -> str:
    lines = []
    for i, h in enumerate(hits, start=1):
        updated = f", updated {h.doc.updated_at.date().isoformat()}" if h.doc.updated_at else ""
        status = f", {h.doc.status}" if h.doc.status else ""
        stale = " - possibly outdated" if h.stale else ""
        link = f"[{h.citation_title}]({h.doc.url})" if h.doc.url else h.citation_title
        lines.append(f"{i}. {link} ({h.doc.doc_type.value}{status}{updated}){stale}")
    return "\n".join(lines)


def _missing_refs_line(analysis: QueryAnalysis, store: EvidenceStore) -> str:
    """"CHG-71862 isn't in the knowledge base." for named tickets a successful lookup reported missing.

    Only the "Not found in the index: ..." note counts: a lookup that failed (backend error) proves nothing.
    """
    reported = {r.strip() for n in store.notes if n.startswith(NOT_FOUND_NOTE)
                for r in n[len(NOT_FOUND_NOTE):].split(",")}
    missing = [i for i in analysis.record_ids if i in reported]
    missing += [f"Ticket {n}" for n in analysis.record_numbers if f"#{n}" in reported]
    if not missing:
        return ""
    names = missing[0] if len(missing) == 1 else ", ".join(missing[:-1]) + " and " + missing[-1]
    return f"{names} {'isn' if len(missing) == 1 else 'aren'}'t in the knowledge base."


def _is_strong(hit: SearchHit, s: Settings) -> bool:
    """A cited hit that clearly matches the question. Works whether or not rerank ran:
    without rerank a hit has no relevance, so its vector or hybrid score is used instead."""
    if "id" in hit.matched_by:
        return True
    if hit.relevance is not None:
        return hit.relevance >= s.strong_relevance
    if "hybrid" in hit.matched_by:
        return hit.score >= s.strong_hybrid_score
    if hit.vector_score is not None:
        return hit.vector_score >= s.strong_vector_score
    return False  # keyword-only match: no calibrated score to trust


def _confidence(report: GroundingReport, citations: list[Citation], evidence: list[SearchHit],
                handoff: SupportHandoff | None, s: Settings) -> str:
    if not report.passed:
        return "low"
    cited = {c.index for c in citations}
    cited_hits = [evidence[i - 1] for i in cited if 0 < i <= len(evidence)]
    strong = any(_is_strong(h, s) for h in cited_hits)
    support_agrees = handoff is None or handoff.evidence_sufficient or not handoff.findings
    if (report.citation_coverage >= 0.95 and len(cited) >= 2 and strong and support_agrees
            and not any(h.stale for h in cited_hits)):
        return "high"
    return "medium"


class Orchestrator:
    def __init__(self, settings: Settings, llm: LLM, searcher: HybridSearcher,
                 guard: ContentGuard | None = None, *, intent_llm: LLM | None = None) -> None:
        self.s = settings
        self.searcher = searcher
        self.support_agent = SupportAgent(settings, llm, intent_llm)
        self.summary_agent = SummaryAgent(settings, llm)
        self.guard = guard or NoopGuard()

    def ask(self, question: str, user: UserContext, request_id: str | None = None,
            clarification_reply: bool = False) -> AgentAnswer:
        """`clarification_reply`: the question is the engineer's reply to a clarification (original question +
        detail). It skips the pre-search clarification checks and is never asked again (one round only)."""
        request_id = request_id or uuid.uuid4().hex
        structlog.contextvars.bind_contextvars(request_id=request_id, user_id=user.user_id)
        timings: dict[str, int] = {}
        usage = UsageMeter()
        trace: list[AgentStep] = []
        warnings: list[str] = []
        not_found = ""  # "CHG-71862 isn't in the knowledge base." once the named tickets were looked up

        def step(action: str, detail: str = "") -> None:
            trace.append(AgentStep(agent=ORCHESTRATOR, action=action, detail=detail))

        def respond(status: AnswerStatus, markdown: str, **kw: object) -> AgentAnswer:
            step("respond", status.value)
            if not_found and status not in (AnswerStatus.BLOCKED, AnswerStatus.REFUSED):
                markdown = f"{not_found}\n\n{markdown}"
            ans = AgentAnswer(request_id=request_id, status=status, question=question, answer_markdown=markdown,
                              usage=usage.totals, latency_ms=timings, trace=trace, warnings=warnings, **kw)
            log.info("answer", status=status.value, confidence=ans.confidence, latency_ms=timings,
                     usage=usage.totals, sources=len(ans.sources), steps=len(trace))
            structlog.contextvars.clear_contextvars()
            return ans

        # 1. Input guardrails
        if err := validate_question(question, self.s.max_question_chars):
            return respond(AnswerStatus.BLOCKED, err, confidence="none")
        clean_question = redact(question).text if self.s.redact_pii else question
        if reason := self.guard.check(clean_question, "INPUT"):
            return respond(AnswerStatus.BLOCKED, reason, confidence="none")

        # 2. Query understanding
        with timed(timings, "analyze"):
            analysis = analyze_query(clean_question)
        step("analyze_query", f"intent={analysis.intent.value} ids={analysis.record_ids + analysis.record_numbers}")
        if clarification_reply:
            step("clarification_reply", "pre-search clarification skipped")
        elif analysis.needs_clarification:  # regex says too vague: never reaches the Support Agent
            question_text = analysis.clarification_question or DEFAULT_CLARIFICATION
            log.info("clarification", outcome="needs_clarification", source="regex", reason="too_short",
                     guarded=False, options=0, clarification_reply=False)
            return respond(AnswerStatus.NEEDS_CLARIFICATION, question_text,
                           clarification_question=question_text, confidence="none")

        # 3. Support Agent: understand (intent gate + classifier, AD-21), then gather + triage evidence
        #    (direct search with the regex analysis if the model is unavailable)
        store = EvidenceStore()
        tools = KnowledgeTools(self.searcher, store, analysis.expansions, self.s.redact_pii)
        handoff: SupportHandoff | None = None
        early = ""  # out_of_scope / needs_clarification: answered after the timer so latency includes it
        step("delegate", "Support Agent")
        with timed(timings, "support_agent"):
            try:
                handoff = self.support_agent.run(clean_question, analysis, tools, usage, trace,
                                                 clarification_reply=clarification_reply)
                if handoff.stopped_reason == "refusal":
                    return respond(AnswerStatus.REFUSED, REFUSED_MSG, confidence="none")
                if handoff.stopped_reason in ("out_of_scope", "needs_clarification"):
                    early = handoff.stopped_reason
                analysis = handoff.analysis or analysis
                if handoff.dropped_findings:
                    warnings.append(f"{handoff.dropped_findings} Support Agent finding(s) referenced records "
                                    "that were not retrieved and were discarded.")
            except LLMError as exc:
                log.warning("support_agent_unavailable", error=str(exc))
                warnings.append("Support Agent was unavailable; used direct search instead.")
                self._direct_search(clean_question, analysis, store)
                step("direct_search", f"{len(store.hits)} hits")
        if not early:
            not_found = _missing_refs_line(analysis, store)
            if not_found:
                step("refs_not_found", not_found)
        if early == "out_of_scope":
            step("out_of_scope", "classifier in_scope=false, no refs, regex intent general")
            return respond(AnswerStatus.INSUFFICIENT_EVIDENCE, OUT_OF_SCOPE_MSG, confidence="none")
        if early == "needs_clarification":
            q = analysis.clarification_question or ""
            replaced = not q or bool(self.guard.check(q, "OUTPUT"))
            if replaced:
                q = DEFAULT_CLARIFICATION
            step("needs_clarification", f"source=llm guarded={replaced}")
            log.info("clarification", outcome="needs_clarification", source="llm", reason="classifier",
                     guarded=replaced, options=0, clarification_reply=False)
            return respond(AnswerStatus.NEEDS_CLARIFICATION, q, clarification_question=q, confidence="none")
        if store.injection_flags:
            warnings.append(f"{store.injection_flags} retrieved passage(s) contained instruction-like text "
                            "that was removed.")

        # 4. Evidence selection
        # With whole-record expansion the token budget is applied per record after expansion, so the
        # chunk-level pick here is bounded only by the hard ceiling.
        pick_budget = self.s.context_token_ceiling if self.s.expand_full_records else self.s.context_token_budget
        evidence = select_evidence(store.ranked(), [analysis.intent, *analysis.secondary_intents], self.s.top_k,
                                   self.s.max_chunks_per_doc, pick_budget, pinned_ids=analysis.record_ids)
        step("select_evidence", f"{len(evidence)} of {len(store.hits)} chunks")
        # On a reply, a grounded brief (sufficient + findings) wins over a repeated question: answer it.
        grounded_reply = (clarification_reply and handoff is not None and handoff.evidence_sufficient
                          and bool(handoff.findings))
        if handoff is not None and handoff.clarification_question and not grounded_reply:
            # The Support Agent can't answer without guessing (ambiguous match, missing key detail, nothing
            # relevant): ask its question instead of calling the Summary Agent. The engineer's reply is a new ask.
            # Candidates it names are pinned so they always appear in the sources.
            q, options = handoff.clarification_question, handoff.clarification_options
            named = extract_refs("\n".join([q, *options])).ids
            evidence = select_evidence(store.ranked(), [analysis.intent, *analysis.secondary_intents],
                                       self.s.top_k, self.s.max_chunks_per_doc, pick_budget,
                                       pinned_ids=[*analysis.record_ids, *named])
            if clarification_reply:  # one round only: still ambiguous after a reply -> "not found"
                return self._not_found_after_reply(respond, step, evidence, "support_agent_asked_again")
            guarded = handoff.clarification_replaced
            reason = (f"replaced:{handoff.clarification_replaced_reason}" if handoff.clarification_replaced
                      else "agent_question")
            if self.guard.check("\n".join([q, *options]), "OUTPUT"):
                q, options, guarded, reason = DEFAULT_CLARIFICATION, [], True, "guardrail"
            step("needs_clarification", f"source=support_agent guarded={guarded} options={len(options)}")
            log.info("clarification", outcome="needs_clarification", source="support_agent", reason=reason,
                     guarded=guarded, options=len(options), clarification_reply=False)
            body = q + ("\n\n### Closest records\n" + _sources_markdown(evidence) if evidence else "")
            return respond(AnswerStatus.NEEDS_CLARIFICATION, body, clarification_question=q,
                           clarification_options=options, confidence="none", sources=evidence)
        if not evidence:
            msg = ("I couldn't find anything in Ivanti, Confluence or SharePoint that answers this. "
                   "Try adding the exact error message, the affected service or application, or an Ivanti "
                   "ticket number.")
            if store.notes:
                msg += "\n\n" + "\n".join(f"- {n}" for n in store.notes)
            return respond(AnswerStatus.INSUFFICIENT_EVIDENCE, msg, confidence="none")

        # 4b. Whole records: every chunk of each selected record, fitted to the dynamic token budget
        if self.s.expand_full_records:
            evidence = self._expand_records(evidence, analysis.record_ids, store, warnings, step)

        # 5. Summary Agent writes the answer + 6. verifier (one corrective retry)
        known_ids, known_numbers = store.known_record_ids(), store.known_record_numbers()
        brief = handoff.render() if handoff else ""
        draft: DraftAnswer | None = None
        report: GroundingReport | None = None
        with timed(timings, "summary_agent"):
            try:
                problems: list[str] | None = None
                for attempt in range(1, 3):
                    step("delegate", f"Summary Agent (attempt {attempt})")
                    draft = self.summary_agent.run(clean_question, evidence, brief, store.notes, usage,
                                                   retry_problems=problems)
                    trace.append(AgentStep(agent=SummaryAgent.persona.name, skill="grounded-summary",
                                           action="write_answer", results=len(draft.citations)))
                    report = verify(draft, known_ids, self.s.min_citation_coverage, known_numbers)
                    step("verify_grounding", "passed" if report.passed else "; ".join(report.reasons))
                    if report.passed or draft.stop_reason == "refusal":
                        break
                    problems = report.reasons
                    log.warning("grounding_failed", reasons=report.reasons)
            except LLMError as exc:
                warnings.append(str(exc))

        if draft is None or report is None or not report.passed:
            if draft is not None and draft.stop_reason == "refusal":
                return respond(AnswerStatus.REFUSED, REFUSED_MSG, confidence="none", sources=evidence,
                               grounding=report)
            msg = ("I found related records but couldn't produce an answer that is fully supported by them, "
                   "so I'm not summarising. Please review these sources directly:\n\n" + _sources_markdown(evidence))
            return respond(AnswerStatus.INSUFFICIENT_EVIDENCE, msg, confidence="low", sources=evidence,
                           grounding=report)

        # 7. Output guardrail + final response
        body = draft.markdown
        if reason := self.guard.check(body, "OUTPUT"):
            return respond(AnswerStatus.BLOCKED, reason, confidence="none")
        if not draft.citations and (handoff is None or not handoff.evidence_sufficient):
            # Searched, but nothing matched: the answer cites nothing, so ask the engineer to narrow it down
            # instead of reporting "answered". The nearest records stay visible, labelled as not matching.
            if clarification_reply:  # one round only
                return self._not_found_after_reply(respond, step, evidence, "no_match citations=0",
                                                   grounding=report)
            step("needs_clarification", "source=no_match citations=0")
            log.info("clarification", outcome="needs_clarification", source="no_match", reason="citations=0",
                     guarded=False, options=0, clarification_reply=False)
            body += "\n\n### Closest records (not a match)\n" + _sources_markdown(evidence)
            return respond(AnswerStatus.NEEDS_CLARIFICATION, body, clarification_question=NO_MATCH_CLARIFICATION,
                           confidence="none", sources=evidence, grounding=report)
        stale_cited = [evidence[c.index - 1].citation_title for c in draft.citations if evidence[c.index - 1].stale]
        if stale_cited:
            warnings.append("Cited SOP(s) not updated in over a year: " + "; ".join(sorted(set(stale_cited))))
        body += "\n\n### Sources\n" + _sources_markdown(evidence)
        citations = list({c.index: c for c in draft.citations}.values())
        return respond(AnswerStatus.ANSWERED, body, citations=citations, sources=evidence, grounding=report,
                       confidence=_confidence(report, citations, evidence, handoff, self.s))

    @staticmethod
    def _not_found_after_reply(respond: Callable[..., AgentAnswer], step: Callable[[str, str], None],
                               evidence: list[SearchHit], reason: str, **kw: object) -> AgentAnswer:
        """The engineer already answered a clarification: report "not found" instead of asking again."""
        step("not_found_after_reply", reason)
        log.info("clarification", outcome="not_found_after_reply", source=reason.split()[0], reason=reason,
                 guarded=False, options=0, clarification_reply=True)
        body = NOT_FOUND_AFTER_REPLY
        if evidence:
            body += "\n\n### Closest records (not a match)\n" + _sources_markdown(evidence)
        return respond(AnswerStatus.INSUFFICIENT_EVIDENCE, body, confidence="none", sources=evidence, **kw)

    def _expand_records(self, evidence: list[SearchHit], pinned_ids: list[str], store: EvidenceStore,
                        warnings: list[str], step: Callable[[str, str], None]) -> list[SearchHit]:
        parents = list(dict.fromkeys(h.doc.parent_id for h in evidence))
        try:
            chunks = self.searcher.get_chunks(parents)
        except Exception as exc:  # degrade to the matched chunks rather than fail the answer
            log.warning("record_expansion_failed", error=str(exc))
            warnings.append("Couldn't load the full text of the matched records; the answer uses only the "
                            "sections that matched.")
            chunks = {}
        expanded, report = assemble_records(evidence, chunks, self.s.context_token_budget,
                                            self.s.context_token_ceiling, pinned_ids)
        store.add_context([p for h in expanded for p in h.parts])
        step("expand_records", f"{len(expanded)} records, {report.parts} parts, ~{report.tokens} tokens, "
                               f"budget {report.budget}{' (raised)' if report.grew else ''}, "
                               f"dropped {len(report.dropped)}")
        log.info("expand_records", records=len(expanded), parts=report.parts, tokens=report.tokens,
                 budget=report.budget, grew=report.grew, dropped=report.dropped, trimmed=len(report.trimmed))
        if report.trimmed:
            warnings.append("Some records were too long to read in full; parts of "
                            + "; ".join(report.trimmed) + " were left out (the matching parts were kept).")
        return expanded

    def _direct_search(self, question: str, analysis: QueryAnalysis, store: EvidenceStore) -> None:
        store.add(self.searcher.get_records(analysis.record_ids, analysis.record_numbers))
        hits, notes = self.searcher.search(question, analysis.filters, analysis.expansions)
        store.add(hits)
        store.notes.extend(notes)
