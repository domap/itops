from fakes import (
    FakeEmbedder,
    FakeSearchBackend,
    ScriptedLLM,
    corpus,
    message,
    settings,
    text_block,
    tool_use,
)
from fastapi.testclient import TestClient

from itops_agent.agents.llm import LLMError
from itops_agent.agents.support_agent import MAX_CLARIFICATION_OPTION_CHARS, MAX_CLARIFICATION_QUESTION_CHARS
from itops_agent.models import AnswerStatus, UserContext
from itops_agent.orchestrator import NOT_FOUND_AFTER_REPLY, Orchestrator
from itops_agent.retrieval.query_analyzer import DEFAULT_CLARIFICATION
from itops_agent.retrieval.search import HybridSearcher

USER = UserContext(user_id="eng1")


def build(support, summary, **kw):
    s = settings(**kw)
    emb = FakeEmbedder()
    searcher = HybridSearcher(s, FakeSearchBackend(corpus(), emb), emb)
    llm = ScriptedLLM(s, support, summary)
    return Orchestrator(s, llm, searcher), llm


def cited_answer(params):
    """Summary Agent reply citing evidence blocks, like Claude does with search_result citations."""
    first = params["messages"][0]["content"][0]
    return message([
        text_block("## Summary\n"),
        text_block("The 502 errors on checkout-api were caused by pgbouncer pool exhaustion on payments-db",
                   [{"search_result_index": 0, "source": first["source"], "title": first["title"],
                     "cited_text": "connection pool exhausted"}]),
        text_block(".\n## Recommended steps\n"),
        text_block("1. Drain traffic, restart pgbouncer and verify with SHOW POOLS",
                   [{"search_result_index": 1, "source": "", "cited_text": "systemctl restart pgbouncer"}]),
        text_block(".\n## Confidence & gaps\nGood coverage."),
    ])


SUPPORT_TOOL_TURN = message([
    tool_use("search_incidents", {"query": "checkout 502", "statuses": [], "priorities": [],
                                  "updated_within_days": 0}, "t1"),
    tool_use("search_sops", {"query": "restart pgbouncer", "source_systems": []}, "t2"),
], stop_reason="tool_use")
HANDOFF = {"findings": [{"statement": "Same 502 symptom resolved by restarting pgbouncer",
                         "sources": ["INC-10234"]}],
           "likely_cause": "pgbouncer pool exhaustion on payments-db",
           "recommended_sops": ["Runbook: restart pgbouncer safely"], "gaps": [], "evidence_sufficient": True,
           "clarification_question": "", "clarification_options": []}
SUPPORT_HANDOFF = message([tool_use("handoff_to_summary_agent", HANDOFF, "h1")], stop_reason="tool_use")


def test_happy_path_returns_verified_cited_answer():
    orch, llm = build([SUPPORT_TOOL_TURN, SUPPORT_HANDOFF], [cited_answer])
    ans = orch.ask("checkout-api is throwing 502 errors, how do I fix it?", USER)
    assert ans.status == AnswerStatus.ANSWERED
    assert ans.grounding and ans.grounding.passed
    assert "[1]" in ans.answer_markdown and "### Sources" in ans.answer_markdown
    assert ans.confidence in ("high", "medium")
    assert ans.citations and ans.sources
    # both parallel tool results went back in ONE user message
    second = llm.requests[1]["messages"]
    assert [b["tool_use_id"] for b in second[-1]["content"]] == ["t1", "t2"]
    # Bedrock model ids and effort are passed through
    assert llm.requests[0]["model"] == "anthropic.claude-opus-5-5"
    assert llm.requests[0]["output_config"] == {"effort": "medium"}
    # the Support Agent's brief reaches the Summary Agent
    summary_req = next(r for r in llm.requests if "tools" not in r)
    assert "<support_agent_brief>" in str(summary_req["messages"][0]["content"][-1])
    assert "pgbouncer pool exhaustion" in str(summary_req["messages"][0]["content"][-1])
    # the caller gets a trace of who did what
    agents = [t.agent for t in ans.trace]
    assert agents[0] == "Orchestrator" and agents[-1] == "Orchestrator"
    assert {"Support Agent", "Summary Agent"} <= set(agents)
    skills = {t.skill for t in ans.trace if t.agent == "Support Agent"}
    assert {"incident-triage", "sop-lookup", "handoff"} <= skills
    assert ans.clarification_question is None and ans.clarification_options == []
    assert "clarify=no" in next(t.detail for t in ans.trace if t.skill == "handoff")


def test_ticket_ids_are_fetched_deterministically_before_the_agent_runs():
    orch, llm = build([SUPPORT_HANDOFF], [cited_answer])
    ans = orch.ask("summarise incident 10234 for the handover", USER)
    first_user = llm.requests[0]["messages"][0]["content"]
    assert any(b.get("type") == "search_result" and b["title"].startswith("INC-10234") for b in first_user)
    assert ans.sources[0].doc.record_id == "INC-10234"


def test_hallucinated_id_triggers_retry_then_degrades():
    def hallucinating(params):
        first = params["messages"][0]["content"][0]
        return message([text_block("This is the same as INC-77777 and was fixed by a restart",
                                   [{"search_result_index": 0, "source": first["source"], "cited_text": "x"}])])
    orch, llm = build([SUPPORT_TOOL_TURN, SUPPORT_HANDOFF], [hallucinating, hallucinating])
    ans = orch.ask("checkout-api is throwing 502 errors", USER)
    assert ans.status == AnswerStatus.INSUFFICIENT_EVIDENCE
    assert "INC-77777" not in ans.answer_markdown
    assert ans.sources and ans.confidence == "low"
    retry = [r for r in llm.requests if "tools" not in r][1]
    first_req = next(r for r in llm.requests if "tools" not in r)
    first_content, retry_content = first_req["messages"][0]["content"], retry["messages"][0]["content"]
    assert retry_content[:len(first_content)] == first_content  # prefix unchanged
    assert "grounding_check_failed" in retry_content[-1]["text"]  # corrective note appended


def test_retry_can_recover():
    def uncited(params):
        return message([text_block("Restart everything and hope for the best, it usually works out fine.")])
    orch, _ = build([SUPPORT_TOOL_TURN, SUPPORT_HANDOFF], [uncited, cited_answer])
    assert orch.ask("checkout-api is throwing 502 errors", USER).status == AnswerStatus.ANSWERED


def test_support_agent_findings_about_unretrieved_records_are_dropped():
    bad = {**HANDOFF, "findings": [*HANDOFF["findings"],
                                   {"statement": "Also see INC-66666", "sources": ["INC-66666"]}]}
    orch, llm = build([SUPPORT_TOOL_TURN, message([tool_use("handoff_to_summary_agent", bad, "h1")],
                                                  stop_reason="tool_use")], [cited_answer])
    ans = orch.ask("checkout-api is throwing 502 errors", USER)
    assert ans.status == AnswerStatus.ANSWERED
    assert "INC-66666" not in str(next(r for r in llm.requests if "tools" not in r)["messages"])
    assert any("discarded" in w for w in ans.warnings)


def test_support_agent_without_handoff_still_works():
    orch, _ = build([SUPPORT_TOOL_TURN, message([text_block("- found incidents and an SOP")])], [cited_answer])
    assert orch.ask("checkout-api is throwing 502 errors", USER).status == AnswerStatus.ANSWERED


def test_no_evidence_is_honest():
    orch, _ = build([SUPPORT_HANDOFF], [])
    ans = orch.ask("quantum flux capacitor misalignment detected", USER)
    assert ans.status == AnswerStatus.INSUFFICIENT_EVIDENCE and ans.confidence == "none"
    assert "couldn't find" in ans.answer_markdown


def test_vague_question_asks_for_clarification():
    orch, llm = build([], [])
    ans = orch.ask("help", USER)
    assert ans.status == AnswerStatus.NEEDS_CLARIFICATION and not llm.requests


def test_llm_outage_falls_back_to_direct_search_and_sources():
    orch, _ = build([LLMError("down")], [LLMError("down")])
    ans = orch.ask("checkout-api is throwing 502 errors", USER)
    assert ans.status == AnswerStatus.INSUFFICIENT_EVIDENCE
    assert ans.sources and "INC-10234" in ans.answer_markdown
    assert any("Support Agent was unavailable" in w for w in ans.warnings)


def test_refusal_is_reported():
    orch, _ = build([message([], stop_reason="refusal")], [])
    assert orch.ask("checkout-api is throwing 502 errors", USER).status == AnswerStatus.REFUSED


def test_agent_iterations_are_bounded():
    loop = [message([tool_use("search_sops", {"query": "pgbouncer", "source_systems": []}, f"t{i}")],
                    stop_reason="tool_use") for i in range(10)]
    orch, llm = build(loop, [cited_answer], max_agent_iterations=3)
    orch.ask("how do I restart pgbouncer", USER)
    assert len([r for r in llm.requests if "tools" in r]) == 3


def test_pii_redacted_before_model_sees_question():
    orch, llm = build([SUPPORT_HANDOFF], [cited_answer])
    orch.ask("checkout-api 502 errors, user bob@corp.com reported it, password=hunter2", USER)
    sent = str(llm.requests[0]["messages"])
    assert "bob@corp.com" not in sent and "hunter2" not in sent


def test_api_endpoints():
    from itops_agent.api.app import app
    from itops_agent.api.auth import current_user
    from itops_agent.container import get_orchestrator

    orch, _ = build([SUPPORT_TOOL_TURN, SUPPORT_HANDOFF], [cited_answer])
    app.dependency_overrides[get_orchestrator] = lambda: orch
    app.dependency_overrides[current_user] = lambda: UserContext(user_id="eng1", roles=["ITOps.User"])
    try:
        client = TestClient(app)
        assert client.get("/healthz").json()["status"] == "ok"
        r = client.post("/v1/ask", json={"question": "checkout-api is throwing 502 errors"},
                        headers={"X-Request-Id": "req-1"})
        # The server generates request ids; the client header is ignored.
        assert r.status_code == 200 and r.json()["status"] == "answered"
        assert r.json()["request_id"] == r.headers["X-Request-Id"] != "req-1"
        fb = client.post("/v1/feedback", json={"request_id": r.json()["request_id"], "rating": "up"})
        assert fb.status_code == 202
    finally:
        app.dependency_overrides.clear()


NO_MATCH_HANDOFF = message([tool_use("handoff_to_summary_agent", {
    "findings": [], "likely_cause": "", "recommended_sops": [],
    "gaps": ["No CMDB-related records were found"], "evidence_sufficient": False,
    "clarification_question": "", "clarification_options": []}, "h1")], stop_reason="tool_use")


def uncited_not_found(params):
    return message([text_block("## Summary\nNo incidents related to CMDB were found in the search results.\n"
                               "## Confidence & gaps\nThe evidence does not cover the question.")])


def test_search_with_no_matching_records_asks_to_refine():
    orch, _ = build([SUPPORT_TOOL_TURN, NO_MATCH_HANDOFF], [uncited_not_found])
    ans = orch.ask("show me the incidents related to CMDB", USER)
    assert ans.status == AnswerStatus.NEEDS_CLARIFICATION
    assert ans.clarification_question and "narrow it down" in ans.clarification_question
    assert ans.confidence == "none" and not ans.citations
    assert ans.sources and "Closest records (not a match)" in ans.answer_markdown
    assert any(t.action == "needs_clarification" and "no_match" in t.detail for t in ans.trace)


# ---------------------------------------------------------------- agent-driven clarification (after searching)

class BlockingGuard:
    def __init__(self, blocked: str) -> None:
        self.blocked = blocked

    def check(self, text, source):
        return "blocked" if self.blocked in text else None


def asking_handoff(question, options=(), tid="h1"):
    return message([tool_use("handoff_to_summary_agent", {
        "findings": [], "likely_cause": "", "recommended_sops": [], "gaps": [], "evidence_sufficient": False,
        "clarification_question": question, "clarification_options": list(options)}, tid)], stop_reason="tool_use")


def summary_requests(llm):
    return [r for r in llm.requests if "tools" not in r]


def clarify_step(ans):
    return next(t for t in ans.trace if t.action == "needs_clarification")


def test_ambiguous_match_asks_which_candidate_without_summary_agent():
    question = "Do you mean INC-10234 (checkout 502 errors) or PRB-512 (pgbouncer pool exhaustion)?"
    orch, llm = build([SUPPORT_TOOL_TURN, asking_handoff(question, ["INC-10234 checkout 502 errors",
                                                                    "PRB-512 pgbouncer pool exhaustion"])], [])
    ans = orch.ask("what happened with the payment issue last week?", USER)
    assert ans.status == AnswerStatus.NEEDS_CLARIFICATION and ans.confidence == "none"
    assert ans.clarification_question == question
    assert ans.clarification_options == ["INC-10234 checkout 502 errors", "PRB-512 pgbouncer pool exhaustion"]
    assert not summary_requests(llm)
    assert ans.sources and not ans.citations
    assert ans.answer_markdown.startswith(question) and "### Closest records" in ans.answer_markdown
    assert clarify_step(ans).detail == "source=support_agent guarded=False options=2"
    assert "clarify=yes" in next(t.detail for t in ans.trace if t.skill == "handoff")


def test_missing_key_detail_asks_for_it():
    question = "Which environment is affected: production or staging?"
    orch, llm = build([SUPPORT_TOOL_TURN, asking_handoff(question, ["Production", "Staging"])], [])
    ans = orch.ask("checkout-api is throwing 502 errors", USER)
    assert ans.status == AnswerStatus.NEEDS_CLARIFICATION
    assert ans.clarification_question == question and ans.clarification_options == ["Production", "Staging"]
    assert not summary_requests(llm)


def test_nothing_matches_uses_the_agents_tailored_question():
    question = "I found no CMDB incidents. Which CI class or CMDB sync job do you mean?"
    search = {"query": "quantum flux capacitor misalignment", "doc_types": [], "updated_within_days": 0}
    no_hits = message([tool_use("search_knowledge_base", search, "t1")], stop_reason="tool_use")
    orch, llm = build([no_hits, asking_handoff(question)], [])
    ans = orch.ask("quantum flux capacitor misalignment detected", USER)
    assert ans.status == AnswerStatus.NEEDS_CLARIFICATION
    assert ans.clarification_question == ans.answer_markdown == question
    assert ans.sources == [] and ans.clarification_options == []
    assert not summary_requests(llm)


def test_unsafe_clarification_uses_default_without_options():
    orch, _ = build([SUPPORT_TOOL_TURN, asking_handoff("Which evil environment?", ["Production"])], [])
    orch.guard = BlockingGuard("evil")
    ans = orch.ask("checkout-api is throwing 502 errors", USER)
    assert ans.status == AnswerStatus.NEEDS_CLARIFICATION
    assert ans.clarification_question == DEFAULT_CLARIFICATION and ans.clarification_options == []
    assert clarify_step(ans).detail.startswith("source=support_agent guarded=True")


def test_unsafe_option_also_triggers_the_default():
    orch, _ = build([SUPPORT_TOOL_TURN, asking_handoff("Which environment?", ["Production", "evil"])], [])
    orch.guard = BlockingGuard("evil")
    ans = orch.ask("checkout-api is throwing 502 errors", USER)
    assert ans.clarification_question == DEFAULT_CLARIFICATION and ans.clarification_options == []


def test_question_naming_unretrieved_record_is_replaced():
    orch, llm = build([SUPPORT_TOOL_TURN, asking_handoff("Do you mean INC-99999?", ["INC-10234"])], [])
    ans = orch.ask("checkout-api is throwing 502 errors", USER)
    assert ans.status == AnswerStatus.NEEDS_CLARIFICATION
    assert ans.clarification_question == DEFAULT_CLARIFICATION and ans.clarification_options == []
    assert "INC-99999" not in ans.answer_markdown
    assert clarify_step(ans).detail.startswith("source=support_agent guarded=True")
    assert not summary_requests(llm)


def test_clarification_options_are_sanitised():
    options = ["INC-10234 checkout", "INC-99999 invented", "x" * 81, "  ", "PRB-512 pgbouncer",
               "INC-10234 checkout", "Production", "production", "PRODUCTION ", "Staging", "Dev"]
    orch, _ = build([SUPPORT_TOOL_TURN, asking_handoff("Which one do you mean?", options)], [])
    ans = orch.ask("checkout-api is throwing 502 errors", USER)
    assert ans.clarification_options == ["INC-10234 checkout", "PRB-512 pgbouncer", "Production", "Staging"]


def test_reply_after_clarification_is_a_fresh_ask_that_can_be_answered():
    question = "Do you mean INC-10234 or PRB-512?"
    orch, llm = build([SUPPORT_TOOL_TURN, asking_handoff(question, ["INC-10234"]),
                       SUPPORT_TOOL_TURN, SUPPORT_HANDOFF], [cited_answer])
    first = orch.ask("checkout-api is throwing 502 errors", USER)
    assert first.status == AnswerStatus.NEEDS_CLARIFICATION
    second = orch.ask(f"{first.question}\n\nINC-10234", USER, clarification_reply=True)
    assert second.status == AnswerStatus.ANSWERED and second.request_id != first.request_id
    assert len(summary_requests(llm)) == 1
    # The reply tells the agent not to ask again (per-request text: in the messages, never the system prompt).
    reply_request = [r for r in llm.requests if "tools" in r][2]
    assert "<clarification_reply>" in str(reply_request["messages"][0]["content"])
    assert "clarification_reply" not in str(reply_request["system"])
    assert any(t.action == "clarification_reply" for t in second.trace)


def test_question_at_the_length_cap_is_kept_and_longer_is_replaced():
    at_cap = "Which one? " + "x" * (MAX_CLARIFICATION_QUESTION_CHARS - len("Which one? "))
    orch, _ = build([SUPPORT_TOOL_TURN, asking_handoff(at_cap, ["Production"])], [])
    ans = orch.ask("checkout-api is throwing 502 errors", USER)
    assert ans.clarification_question == at_cap and ans.clarification_options == ["Production"]

    orch, llm = build([SUPPORT_TOOL_TURN, asking_handoff(at_cap + "x", ["Production"])], [])
    ans = orch.ask("checkout-api is throwing 502 errors", USER)
    assert ans.status == AnswerStatus.NEEDS_CLARIFICATION
    assert ans.clarification_question == DEFAULT_CLARIFICATION and ans.clarification_options == []
    assert clarify_step(ans).detail.startswith("source=support_agent guarded=True")
    assert not summary_requests(llm)


def test_option_length_boundary_80_kept_81_dropped():
    exactly_80, too_long = "a" * MAX_CLARIFICATION_OPTION_CHARS, "b" * (MAX_CLARIFICATION_OPTION_CHARS + 1)
    orch, _ = build([SUPPORT_TOOL_TURN, asking_handoff("Which one?", [exactly_80, too_long, "  Staging  "])], [])
    ans = orch.ask("checkout-api is throwing 502 errors", USER)
    assert ans.clarification_options == [exactly_80, "Staging"]


def test_candidates_named_in_the_question_are_pinned_in_sources():
    fetch = message([tool_use("get_ticket_by_id", {"record_ids": ["INC-10234", "CHG-3301"]}, "t1")],
                    stop_reason="tool_use")
    question = "Do you mean the incident INC-10234 or the change CHG-3301?"
    orch, _ = build([fetch, asking_handoff(question, ["CHG-3301 pgbouncer pool size"])], [], top_k=1)
    ans = orch.ask("what happened with the payments thing last week?", USER)
    assert ans.status == AnswerStatus.NEEDS_CLARIFICATION
    ids = {h.doc.record_id for h in ans.sources}
    assert {"INC-10234", "CHG-3301"} <= ids


def test_reply_that_is_still_ambiguous_returns_not_found_instead_of_asking_again():
    orch, llm = build([SUPPORT_TOOL_TURN, asking_handoff("Which CMDB job?", ["CMDB discovery"])], [])
    ans = orch.ask("show me the incidents related to CMDB\n\nCMDB sync or import failures", USER,
                   clarification_reply=True)
    assert ans.status == AnswerStatus.INSUFFICIENT_EVIDENCE and ans.confidence == "none"
    assert ans.answer_markdown.startswith(NOT_FOUND_AFTER_REPLY)
    assert ans.clarification_question is None and ans.clarification_options == []
    assert ans.sources and "Closest records (not a match)" in ans.answer_markdown
    assert not summary_requests(llm)
    assert not any(t.action == "needs_clarification" for t in ans.trace)
    assert next(t for t in ans.trace if t.action == "not_found_after_reply").detail == "support_agent_asked_again"


def test_reply_with_a_grounded_brief_ignores_a_repeated_question_and_answers():
    grounded = dict(HANDOFF, clarification_question="Which environment?", clarification_options=["Production"])
    handoff = message([tool_use("handoff_to_summary_agent", grounded, "h1")], stop_reason="tool_use")
    orch, llm = build([SUPPORT_TOOL_TURN, handoff], [cited_answer])
    ans = orch.ask("checkout-api is throwing 502 errors\n\nProduction", USER, clarification_reply=True)
    assert ans.status == AnswerStatus.ANSWERED
    assert len(summary_requests(llm)) == 1
    assert not any(t.action in ("needs_clarification", "not_found_after_reply") for t in ans.trace)


def test_reply_with_no_matching_records_returns_not_found_not_the_backstop():
    orch, _ = build([SUPPORT_TOOL_TURN, NO_MATCH_HANDOFF], [uncited_not_found])
    ans = orch.ask("show me the incidents related to CMDB\n\nCMDB discovery", USER, clarification_reply=True)
    assert ans.status == AnswerStatus.INSUFFICIENT_EVIDENCE and ans.confidence == "none"
    assert ans.answer_markdown.startswith(NOT_FOUND_AFTER_REPLY) and ans.sources
    assert ans.clarification_question is None
    assert next(t for t in ans.trace if t.action == "not_found_after_reply").detail == "no_match citations=0"


def test_reply_skips_the_regex_clarification_and_searches():
    orch, llm = build([SUPPORT_TOOL_TURN, SUPPORT_HANDOFF], [cited_answer])
    ans = orch.ask("help", USER, clarification_reply=True)
    assert ans.status != AnswerStatus.NEEDS_CLARIFICATION
    assert [r for r in llm.requests if "tools" in r]  # the Support Agent ran


def test_api_passes_clarification_reply_through():
    from itops_agent.api.app import app
    from itops_agent.api.auth import current_user
    from itops_agent.container import get_orchestrator

    orch, _ = build([SUPPORT_TOOL_TURN, asking_handoff("Which CMDB job?")], [])
    seen: list[bool] = []
    real_ask = orch.ask

    def spy(question, user, request_id=None, clarification_reply=False):
        seen.append(clarification_reply)
        return real_ask(question, user, request_id, clarification_reply)

    orch.ask = spy
    app.dependency_overrides[get_orchestrator] = lambda: orch
    app.dependency_overrides[current_user] = lambda: UserContext(user_id="eng1", roles=["ITOps.User"])
    try:
        client = TestClient(app)
        r = client.post("/v1/ask", json={"question": "show me the incidents related to CMDB\n\nCMDB discovery",
                                         "clarification_reply": True})
        assert r.status_code == 200 and r.json()["status"] == "insufficient_evidence"
        assert seen == [True]
        assert client.post("/v1/ask", json={"question": "x", "clarification_reply": "nope"}).status_code == 422
    finally:
        app.dependency_overrides.clear()


def test_agent_that_never_hands_off_is_unchanged():
    loop = [message([tool_use("search_sops", {"query": "pgbouncer", "source_systems": []}, f"t{i}")],
                    stop_reason="tool_use") for i in range(3)]
    orch, _ = build(loop, [cited_answer], max_agent_iterations=3)
    ans = orch.ask("how do I restart pgbouncer", USER)
    assert not any(t.action == "needs_clarification" and "support_agent" in t.detail for t in ans.trace)
