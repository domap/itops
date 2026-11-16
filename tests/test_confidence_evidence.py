"""Strong-source rule for confidence, and EvidenceStore keeping the best copy of a chunk."""
from fakes import corpus, settings

from itops_agent.models import Citation, GroundingReport, SearchHit
from itops_agent.orchestrator import _confidence, _is_strong
from itops_agent.tools.knowledge_tools import EvidenceStore

S = settings()
PASSED = GroundingReport(citation_coverage=1.0, uncited_sentences=[], unknown_record_ids=[],
                         passed=True, reasons=[])


def hit(i=0, **kw):
    return SearchHit(doc=corpus()[i], **{"score": 0.5, **kw})


# ---------------- _is_strong ----------------

def test_exact_id_match_is_strong():
    assert _is_strong(hit(score=1.0, relevance=1.0, matched_by=["id"]), S)


def test_rerank_relevance_uses_relevance_bar():
    assert _is_strong(hit(relevance=0.6, matched_by=["bm25", "knn", "rerank"]), S)
    assert not _is_strong(hit(relevance=0.3, vector_score=0.95, matched_by=["bm25", "knn", "rerank"]), S)


def test_without_rerank_vector_score_decides():
    # Rerank off: no relevance. Previously such hits could never be strong.
    assert _is_strong(hit(score=0.98, vector_score=0.85, matched_by=["bm25", "knn"]), S)
    assert not _is_strong(hit(score=0.98, vector_score=0.72, matched_by=["bm25", "knn"]), S)


def test_pipeline_mode_hybrid_score_decides():
    assert _is_strong(hit(score=0.8, matched_by=["hybrid"]), S)
    assert not _is_strong(hit(score=0.4, matched_by=["hybrid"]), S)


def test_keyword_only_hit_is_not_strong():
    assert not _is_strong(hit(score=0.5, lexical_rank=1, matched_by=["bm25"]), S)


def test_high_confidence_reachable_without_rerank():
    ev = [hit(0, score=0.98, vector_score=0.9, matched_by=["bm25", "knn"]),
          hit(1, score=0.6, vector_score=0.75, matched_by=["knn"])]
    cites = [Citation(index=1, title="a", source="a", cited_text="x"),
             Citation(index=2, title="b", source="b", cited_text="y")]
    assert _confidence(PASSED, cites, ev, None, S) == "high"
    weak = [h.model_copy(update={"vector_score": 0.72}) for h in ev]
    assert _confidence(PASSED, cites, weak, None, S) == "medium"


# ---------------- EvidenceStore ----------------

def test_store_keeps_exact_id_copy_over_higher_fused_score():
    store = EvidenceStore()
    store.add([hit(score=1.0, relevance=1.0, matched_by=["id"])])
    # Same chunk found again by search with a rerank relevance lower than the id match.
    store.add([hit(score=1.0, relevance=0.4, matched_by=["bm25", "rerank"])])
    (kept,) = store.hits.values()
    assert kept.matched_by == ["id"]


def test_store_ranks_zero_relevance_below_score_only_hits():
    store = EvidenceStore()
    a = hit(0, score=0.9, relevance=0.0, matched_by=["rerank"])
    b = hit(1, score=0.3, matched_by=["bm25"])
    store.add([a, b])
    assert [h.doc.chunk_id for h in store.ranked()] == [b.doc.chunk_id, a.doc.chunk_id]
