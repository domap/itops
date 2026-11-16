"""Whole-record evidence: every chunk of a matched record reaches the Summary Agent, within a dynamic
token budget (15k-token ingestion chunks mean one incident can span several chunks)."""

from fakes import FakeEmbedder, FakeSearchBackend, ScriptedLLM, corpus, message, settings, text_block

from itops_agent.agents.llm import LLMError
from itops_agent.models import DocType, KnowledgeDocument, SearchHit, SourceSystem, UserContext
from itops_agent.orchestrator import Orchestrator
from itops_agent.retrieval.context import AssemblyReport, assemble_records, record_tokens
from itops_agent.retrieval.search import HybridSearcher
from itops_agent.tools.knowledge_tools import MAX_BODY_CHARS, render_search_result

USER = UserContext(user_id="eng1")
FILLER = " noise" * 1200  # ~7200 chars, ~1800 tokens per chunk


def chunk(record: str, i: int, body: str, **kw) -> KnowledgeDocument:
    return KnowledgeDocument(
        chunk_id=f"ivanti:{record}#{i}", parent_id=f"ivanti:{record}", chunk_index=i,
        source_system=SourceSystem.IVANTI, doc_type=kw.pop("doc_type", DocType.INCIDENT), record_id=record,
        record_number=record.split("-")[1], title=kw.pop("title", f"{record} title"), body=body, **kw)


def long_incident() -> list[KnowledgeDocument]:
    return [
        chunk("INC-30001", 0, "Symptoms: order events delayed for downstream services." + FILLER,
              title="Order events delayed", service="Orders"),
        chunk("INC-30001", 1, "Work notes: kafka consumer lag climbing on the orders topic." + FILLER,
              title="Order events delayed", service="Orders"),
        chunk("INC-30001", 2, "Resolution: rebalanced consumer group; root cause tracked in PRB-777." + FILLER,
              title="Order events delayed", service="Orders"),
    ]


def hit(doc: KnowledgeDocument, score: float = 0.9) -> SearchHit:
    return SearchHit(doc=doc, score=score, relevance=score)


# ---------------- retrieval ----------------

def test_get_chunks_returns_every_chunk_in_order():
    emb = FakeEmbedder()
    docs = corpus() + list(reversed(long_incident()))
    searcher = HybridSearcher(settings(), FakeSearchBackend(docs, emb), emb)
    got = searcher.get_chunks(["ivanti:INC-30001", "ivanti:INC-10234"])
    assert [d.chunk_index for d in got["ivanti:INC-30001"]] == [0, 1, 2]
    assert len(got["ivanti:INC-10234"]) == 1


# ---------------- assembly + dynamic budget ----------------

def test_selected_chunk_expands_to_whole_record():
    parts = long_incident()
    out, report = assemble_records([hit(parts[1])], {"ivanti:INC-30001": parts}, budget=100_000,
                                   ceiling=150_000)
    assert len(out) == 1 and [p.chunk_index for p in out[0].parts] == [0, 1, 2]
    assert out[0].doc.chunk_index == 1  # the best-matching chunk stays the representative
    assert out[0].omitted_parts == 0 and report.parts == 3 and not report.grew


def test_two_chunks_of_one_record_merge_into_one_source():
    parts = long_incident()
    other = corpus()[0]
    selected = [hit(parts[2], 0.9), hit(other, 0.8), hit(parts[0], 0.7)]
    out, _ = assemble_records(selected, {"ivanti:INC-30001": parts, other.parent_id: [other]},
                              budget=100_000, ceiling=150_000)
    assert [h.doc.parent_id for h in out] == ["ivanti:INC-30001", other.parent_id]
    assert [p.chunk_index for p in out[0].parts] == [0, 1, 2]


def test_budget_grows_to_fit_top_record_whole():
    parts = long_incident()
    need = record_tokens(parts)
    out, report = assemble_records([hit(parts[1])], {"ivanti:INC-30001": parts}, budget=need // 3,
                                   ceiling=150_000)
    assert report.grew and report.budget == need
    assert len(out[0].parts) == 3 and not report.trimmed


def test_optional_records_go_in_whole_or_not_at_all():
    parts = long_incident()
    second = [chunk("INC-30002", i, f"other incident part {i}" + FILLER) for i in range(3)]
    budget = record_tokens(parts) + record_tokens(second) // 2  # room for the first, half of the second
    out, report = assemble_records([hit(parts[0]), hit(second[0], 0.5)],
                                   {"ivanti:INC-30001": parts, "ivanti:INC-30002": second},
                                   budget=budget, ceiling=150_000)
    assert [h.doc.record_id for h in out] == ["INC-30001"]
    assert report.dropped == ["ivanti:INC-30002"]


def test_pinned_record_is_required_and_grows_budget():
    parts = long_incident()
    other = corpus()[0]
    budget = record_tokens([other]) + 10
    out, report = assemble_records([hit(other), hit(parts[1], 0.4)],
                                   {"ivanti:INC-30001": parts, other.parent_id: [other]},
                                   budget=budget, ceiling=150_000, pinned_ids=["inc-30001"])
    assert {h.doc.record_id for h in out} == {"INC-10234", "INC-30001"}
    assert report.grew and all(h.omitted_parts == 0 for h in out)


def test_record_over_ceiling_is_trimmed_keeping_matched_and_first_parts():
    parts = [chunk("INC-40000", i, f"part {i}" + FILLER) for i in range(6)]
    ceiling = record_tokens(parts[:3])  # room for three parts
    out, report = assemble_records([hit(parts[4])], {"ivanti:INC-40000": parts}, budget=1000,
                                   ceiling=ceiling)
    kept = [p.chunk_index for p in out[0].parts]
    assert 4 in kept and 0 in kept and kept == sorted(kept)
    assert out[0].omitted_parts == 6 - len(kept) and report.trimmed


def test_missing_sibling_fetch_falls_back_to_selected_chunks():
    parts = long_incident()
    out, report = assemble_records([hit(parts[1])], {}, budget=100_000, ceiling=150_000)
    assert [p.chunk_index for p in out[0].parts] == [1]
    assert isinstance(report, AssemblyReport)


# ---------------- rendering ----------------

def test_whole_record_renders_every_part_untruncated():
    parts = long_incident()
    out, _ = assemble_records([hit(parts[1])], {"ivanti:INC-30001": parts}, budget=100_000, ceiling=150_000)
    block, _ = render_search_result(out[0])
    texts = [c["text"] for c in block["content"]]
    assert len(texts) == 4 and "Record parts: 3 of 3 (complete)" in texts[0]
    assert texts[3].startswith("[Part 3 of 3]") and "PRB-777" in texts[3]
    assert all(len(t) > MAX_BODY_CHARS for t in texts[1:])


def test_single_chunk_hit_still_truncated_for_support_agent():
    long = chunk("INC-50000", 0, "x" * (MAX_BODY_CHARS + 500))
    block, _ = render_search_result(hit(long))
    assert block["content"][1]["text"].endswith("…[truncated]")


# ---------------- end to end ----------------

def test_summary_agent_receives_every_part_and_grounding_accepts_ids_from_later_parts():
    s = settings(context_token_budget=2000)  # far below one record: the budget must grow
    emb = FakeEmbedder()
    searcher = HybridSearcher(s, FakeSearchBackend(corpus() + long_incident(), emb), emb)

    def answer(params):
        blocks = params["messages"][0]["content"]
        idx = next(i for i, b in enumerate(blocks) if b.get("title", "").startswith("INC-30001"))
        cite = [{"search_result_index": idx, "source": blocks[idx]["source"], "title": blocks[idx]["title"],
                 "cited_text": "rebalanced consumer group"}]
        return message([text_block("## Summary\n"),
                        text_block("Consumer lag was fixed by rebalancing the consumer group, tracked in PRB-777",
                                   cite),
                        text_block(".\n## Confidence & gaps\nGood coverage.")])

    llm = ScriptedLLM(s, support=[LLMError("support down")], summary=[answer])
    ans = Orchestrator(s, llm, searcher).ask("kafka consumer lag orders topic", USER)

    summary_req = llm.requests[-1]
    block = next(b for b in summary_req["messages"][0]["content"] if b.get("title", "").startswith("INC-30001"))
    assert len(block["content"]) == 4  # metadata + 3 parts
    step = next(t for t in ans.trace if t.action == "expand_records")
    assert "(raised)" in step.detail
    assert ans.status.value == "answered", ans.markdown
