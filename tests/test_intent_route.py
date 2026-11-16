"""Deterministic intent gate (route_intent) and the Support Agent's understand step (offline)."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from fakes import FakeEmbedder, FakeSearchBackend, ScriptedLLM, corpus, settings
from test_intent_classifier import HANDOFF, SEARCH, build, cited_answer, intent_reply

from itops_agent.agents.llm import LLMError, UsageMeter
from itops_agent.agents.support_agent import SupportAgent
from itops_agent.models import AnswerStatus, UserContext
from itops_agent.orchestrator import OUT_OF_SCOPE_MSG
from itops_agent.retrieval.query_analyzer import DEFAULT_CLARIFICATION, IntentRoute, analyze_query, route_intent
from itops_agent.retrieval.search import HybridSearcher
from itops_agent.tools.knowledge_tools import EvidenceStore, KnowledgeTools

NOW = datetime(2026, 11, 8, 15, 0, tzinfo=UTC)
EVAL_CASES = Path(__file__).resolve().parents[1] / "eval" / "intent_set.yaml"
USER_CTX = UserContext(user_id="eng1")


def route(question: str) -> IntentRoute:
    return route_intent(analyze_query(question, NOW))


# ------------------------------------------------------------------ route_intent


@pytest.mark.parametrize(("question", "expected"), [
    # I/O matrix
    ("how do I restart the kafka consumer without losing offsets", IntentRoute("rules", "single-pattern:how_to")),
    ("compare INC-10234 and INC-10240", IntentRoute("rules", "refs-lookup")),
    ("users can't reach SAP after last night's patching", IntentRoute("llm", "cue:after")),
    ("payroll SSO failing since 9am", IntentRoute("llm", "cue:since")),
    ("INC-10234 keeps coming back, what's the permanent fix", IntentRoute("llm", "cue:keeps")),
    ("printer on floor 3", IntentRoute("llm", "no-pattern")),
    ("is there a runbook for when the VPN gateway is down?", IntentRoute("llm", "multi-pattern")),
    # refs lookups and refs with extra intent
    ("summarise incident 10234", IntentRoute("rules", "refs-lookup")),
    ("#3301", IntentRoute("rules", "refs-lookup")),
    ("ticket #3301", IntentRoute("rules", "refs-lookup")),
    ("Show me the details of incident no. 812 please", IntentRoute("rules", "refs-lookup")),
    ("INC-10234 is failing", IntentRoute("rules", "single-pattern:troubleshoot")),
    ("INC-10234 is back again", IntentRoute("llm", "cue:again")),
    # vague questions that match one pattern but name nothing specific -> classifier (may clarify)
    ("it's not working", IntentRoute("llm", "no-subject")),
    ("getting an error", IntentRoute("llm", "no-subject")),
    ("app is down", IntentRoute("llm", "no-subject")),
    ("server slow", IntentRoute("llm", "no-subject")),
    ("system crashed", IntentRoute("llm", "no-subject")),
    ("how do I fix it", IntentRoute("llm", "no-subject")),
    ("the website is down", IntentRoute("llm", "no-subject")),
    # a named service, error or ticket ref is a subject -> stays literal
    ("SAP is down", IntentRoute("rules", "single-pattern:troubleshoot")),
    ("db is slow", IntentRoute("rules", "single-pattern:troubleshoot")),
    ("error 503 on login page", IntentRoute("rules", "single-pattern:troubleshoot")),
    ("Outlook is slow for the finance team", IntentRoute("rules", "single-pattern:troubleshoot")),
    ("getting a 404", IntentRoute("rules", "single-pattern:troubleshoot")),
    ("getting error 500", IntentRoute("rules", "single-pattern:troubleshoot")),
    # contractions, filler words, punctuation and redaction placeholders are not subjects
    ("it didn't work, error", IntentRoute("llm", "no-subject")),
    ("it didn\u2019t work, error", IntentRoute("llm", "no-subject")),
    ("users are getting an error", IntentRoute("llm", "no-subject")),
    ("i am getting errors", IntentRoute("llm", "no-subject")),
    ("app is down.", IntentRoute("llm", "no-subject")),
    ("[REDACTED_EMAIL] getting an error", IntentRoute("llm", "no-subject")),
])
def test_matrix_and_refs(question, expected):
    assert route(question) == expected


def test_reason_precedence():
    # refs-lookup beats everything (status is a lookup word)
    assert route("status of CHG-3301") == IntentRoute("rules", "refs-lookup")
    # cue beats time: first cue in text order, case-insensitive whole words
    assert route("Why did VPN fail last night") == IntentRoute("llm", "cue:why")
    assert route("vpn failing again after the upgrade") == IntentRoute("llm", "cue:again")
    assert route("SSO recurring outage") == IntentRoute("llm", "cue:recurring")
    # "since" is always reported as cue:since
    assert route("why is SSO failing since 9am") == IntentRoute("llm", "cue:since")
    # plain "change" is not a cue; "changed" is
    assert route("status of the database migration change").route == "rules"
    assert route("what changed on the payments API") == IntentRoute("llm", "cue:changed")
    # cue words match whole words only
    assert route("dispatcher service errors").route == "rules"
    # time beats pattern count
    assert route("VPN errors this morning") == IntentRoute("llm", "time:this morning")
    assert route("VPN errors on Monday") == IntentRoute("llm", "time:monday")
    assert route("VPN errors at 10:30") == IntentRoute("llm", "time:10:30")
    assert route("VPN errors from 3 PM") == IntentRoute("llm", "time:3 pm")
    assert route("VPN errors 20 minutes ago") == IntentRoute("llm", "time:20 minutes ago")
    assert route("VPN outage overnight") == IntentRoute("llm", "time:overnight")
    assert route("VPN outage last weekend") == IntentRoute("llm", "time:last weekend")
    assert route("VPN outage at the weekend") == IntentRoute("llm", "time:weekend")
    assert route("VPN outage at midnight") == IntentRoute("llm", "time:midnight")
    assert route("VPN outage at noon") == IntentRoute("llm", "time:noon")
    assert route("VPN outage at 3 a.m.") == IntentRoute("llm", "time:3 a.m.")
    assert route("VPN outage at 3p.m.") == IntentRoute("llm", "time:3p.m.")
    # a parsed regex window makes the unparsed phrases irrelevant
    assert route("VPN errors today since the morning").reason == "cue:since"
    assert route("VPN errors today, Monday") == IntentRoute("rules", "single-pattern:troubleshoot")
    # no-pattern / multi-pattern, then single-pattern naming the matched pattern's intent
    assert route("who owns the order service") == IntentRoute("llm", "no-pattern")
    assert route("runbook for VPN outages") == IntentRoute("llm", "multi-pattern")
    assert route("Outlook is slow for the finance team") == IntentRoute("rules", "single-pattern:troubleshoot")


def test_accepted_over_routing():
    assert route("how do I patch the jenkins agents").route == "llm"
    assert route("open P1 incidents on SSO").route == "llm"


def test_eval_cases_routes():
    cases = [c for c in yaml.safe_load(EVAL_CASES.read_text()) if c.get("route")]
    assert cases
    rules = {c["id"] for c in cases if route(c["question"]).route == "rules"}
    assert rules == {c["id"] for c in cases if c["route"] == "rules"}
    for case in cases:
        assert route(case["question"]).route == case["route"], case["id"]


# ------------------------------------------------------------------ Support Agent understand step


def actions(ans):
    return [(t.agent, t.action) for t in ans.trace]


def test_literal_question_skips_classifier_and_request_is_byte_identical():
    q = "how do I restart the kafka consumer without losing offsets"
    orch, llm = build([HANDOFF], [cited_answer], [intent_reply()])
    ans = orch.ask(q, USER_CTX)
    off, llm_off = build([HANDOFF], [cited_answer], [intent_reply()], intent_classifier_enabled=False)
    ans_off = off.ask(q, USER_CTX)
    assert not llm.intent_requests and not llm_off.intent_requests
    assert llm.requests[0] == llm_off.requests[0]
    step = next(t for t in ans.trace if t.action == "route_intent")
    assert step.agent == "Support Agent" and step.skill == "query-understanding"
    assert step.detail == "route=rules reason=single-pattern:how_to"
    assert all(t.action != "classify_intent" for t in ans.trace)
    assert all(t.action != "route_intent" for t in ans_off.trace)


def test_refs_lookup_is_rules_route():
    orch, llm = build([HANDOFF], [cited_answer], [intent_reply()])
    ans = orch.ask("compare INC-10234 and INC-10240", USER_CTX)
    assert not llm.intent_requests
    assert next(t for t in ans.trace if t.action == "route_intent").detail == "route=rules reason=refs-lookup"


def test_llm_route_traces_route_then_classify_under_support_agent():
    orch, llm = build([HANDOFF], [cited_answer], [intent_reply(secondary_intents=["change_correlation"])])
    ans = orch.ask("users can't reach SAP after last night's patching", USER_CTX)
    assert llm.intent_requests
    acts = actions(ans)
    i = acts.index(("Orchestrator", "delegate"))
    assert acts[i + 1:i + 3] == [("Support Agent", "route_intent"), ("Support Agent", "classify_intent")]
    assert ans.trace[i + 1].detail == "route=llm reason=cue:after"
    assert ans.trace[i + 2].skill == "query-understanding"
    assert "classify" not in ans.latency_ms


def test_out_of_scope_early_outcome_trace_order():
    orch, llm = build(intent=[intent_reply(primary_intent="general", in_scope=False)])
    ans = orch.ask("What is the cafeteria menu for Friday?", USER_CTX)
    assert ans.status == AnswerStatus.INSUFFICIENT_EVIDENCE and ans.answer_markdown == OUT_OF_SCOPE_MSG
    assert not llm.requests
    assert [t.action for t in ans.trace if t.action != "analyze_query"] == [
        "delegate", "route_intent", "classify_intent", "out_of_scope", "respond"]
    assert "support_agent" in ans.latency_ms


def test_clarification_early_outcome_handoff():
    orch, llm = build(intent=[intent_reply(needs_clarification=True, clarification_question="Which printer?")])
    ans = orch.ask("printer on floor 3", USER_CTX)
    assert ans.status == AnswerStatus.NEEDS_CLARIFICATION and ans.clarification_question == "Which printer?"
    assert next(t for t in ans.trace if t.action == "needs_clarification").detail == "source=llm guarded=False"
    assert "support_agent" in ans.latency_ms
    assert not llm.requests and any(t.action == "delegate" for t in ans.trace)


def test_reply_ignores_the_classifier_clarification_and_searches():
    orch, llm = build([SEARCH, HANDOFF], [cited_answer],
                      intent=[intent_reply(needs_clarification=True, clarification_question="Which printer?")])
    ans = orch.ask("printer on floor 3\n\nHP LaserJet on floor 3", USER_CTX, clarification_reply=True)
    assert ans.status != AnswerStatus.NEEDS_CLARIFICATION
    assert not any(t.action == "needs_clarification" for t in ans.trace)
    assert [r for r in llm.requests if "tools" in r]  # the Support Agent searched


def test_support_agent_run_returns_early_handoff_with_analysis():
    s = settings()
    llm = ScriptedLLM(s, intent=[intent_reply(primary_intent="general", in_scope=False)])
    agent = SupportAgent(s, llm)
    handoff = agent.run("What is the cafeteria menu?", analyze_query("What is the cafeteria menu?", NOW),
                        _tools(s), UsageMeter(), [])
    assert handoff.stopped_reason == "out_of_scope" and handoff.iterations == 0
    assert handoff.analysis is not None and handoff.analysis.in_scope is False
    assert not llm.requests


def test_handoff_analysis_always_set_on_normal_run():
    s = settings()
    llm = ScriptedLLM(s, [HANDOFF], intent=[intent_reply()])
    a = analyze_query("Outlook is slow for the finance team", NOW)
    handoff = SupportAgent(s, llm).run("Outlook is slow for the finance team", a, _tools(s), UsageMeter(), [])
    assert handoff.stopped_reason == "handoff" and handoff.analysis == a


def test_regex_clarification_never_invokes_support_agent():
    orch, llm = build(intent=[intent_reply()])
    ans = orch.ask("help", USER_CTX)
    assert ans.clarification_question == DEFAULT_CLARIFICATION
    assert not llm.intent_requests and not llm.requests
    assert all(t.action not in ("delegate", "route_intent") for t in ans.trace)


def test_opus_down_after_understand_uses_regex_analysis_and_counts_classifier_usage(monkeypatch):
    orch, llm = build([LLMError("opus down")], [cited_answer], [intent_reply(
        primary_intent="change_correlation", time_window="last_7d")])
    seen = []
    real = orch._direct_search

    def spy(question, analysis, store):
        seen.append(analysis)
        real(question, analysis, store)

    monkeypatch.setattr(orch, "_direct_search", spy)
    ans = orch.ask("users can't reach SAP after the patching", USER_CTX)
    assert "Support Agent was unavailable; used direct search instead." in ans.warnings
    assert seen and seen[0].intent_source == "rules" and seen[0].filters.updated_after is None
    # classifier + Summary Agent (the failed Opus call returned no usage)
    assert llm.intent_requests and ans.usage["calls"] == 2


def test_classifier_failure_falls_back_and_loop_runs():
    orch, llm = build([SEARCH, HANDOFF], [cited_answer], [LLMError("down")])
    ans = orch.ask("checkout keeps throwing 502 errors", USER_CTX)
    step = next(t for t in ans.trace if t.action == "classify_intent")
    assert step.agent == "Support Agent" and step.detail == "fallback=rules" and step.error
    assert llm.requests and ans.status == AnswerStatus.ANSWERED


# ------------------------------------------------------------------ helpers


def _tools(s):
    emb = FakeEmbedder()
    return KnowledgeTools(HybridSearcher(s, FakeSearchBackend(corpus(), emb), emb), EvidenceStore(), [], False)


def test_vague_literal_question_gets_clarifying_question_without_opus():
    orch, llm = build(intent=[intent_reply(
        primary_intent="troubleshoot", needs_clarification=True,
        clarification_question="Which application is down, and what error do users see?")])
    ans = orch.ask("app is down", USER_CTX)
    assert ans.status == AnswerStatus.NEEDS_CLARIFICATION
    assert ans.clarification_question == "Which application is down, and what error do users see?"
    route_step = next(t for t in ans.trace if t.action == "route_intent")
    assert route_step.detail == "route=llm reason=no-subject"
    assert next(t for t in ans.trace if t.action == "needs_clarification").detail == "source=llm guarded=False"
    assert llm.intent_requests and not llm.requests  # classifier asked; no Support Agent Opus request


def test_vague_literal_question_searches_when_classifier_fails():
    orch, llm = build([HANDOFF], [], [LLMError("down")])
    ans = orch.ask("app is down", USER_CTX)
    assert ans.status != AnswerStatus.NEEDS_CLARIFICATION
    assert next(t for t in ans.trace if t.action == "classify_intent").detail == "fallback=rules"
    assert llm.requests  # search proceeds, as before
