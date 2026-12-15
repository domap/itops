from datetime import UTC, datetime

from fakes import FakeEmbedder, FakeSearchBackend, corpus, settings

from itops_agent.models import DocType, Intent, SearchFilters
from itops_agent.retrieval.context import select_evidence
from itops_agent.retrieval.ivanti import extract_refs, parse_one
from itops_agent.retrieval.query_analyzer import analyze_query
from itops_agent.retrieval.search import HybridSearcher, rrf_fuse


def searcher(**kw):
    emb = FakeEmbedder()
    backend = FakeSearchBackend(corpus(), emb)
    return HybridSearcher(settings(**kw), backend, emb), backend


# ---------------- query analysis ----------------

def test_ivanti_references_are_normalised():
    refs = extract_refs("see incident 10234, INC-10235, inc10236, Problem #512, CR 3301, rfc-3302 and #4444")
    assert sorted(refs.ids) == ["CHG-3301", "CHG-3302", "INC-10234", "INC-10235", "INC-10236", "PRB-512"]
    assert refs.numbers == ["4444"]


def test_ordinary_numbers_are_not_tickets():
    assert not extract_refs("change 30 settings, restart 2 nodes, error 502, port 8080")


def test_parse_one():
    assert parse_one("incident 10234") == ("INC-10234", None)
    assert parse_one("10234") == (None, "10234")
    assert parse_one("hello") == (None, None)


def test_intent_detection():
    assert analyze_query("How do I restart pgbouncer?").intent == Intent.HOW_TO
    assert analyze_query("checkout-api is returning 502 errors").intent == Intent.TROUBLESHOOT
    assert analyze_query("what changed on payments-db last week").intent == Intent.CHANGE_CORRELATION
    assert analyze_query("root cause of the pgbouncer exhaustion").intent == Intent.ROOT_CAUSE
    assert analyze_query("summarise incident 10234").intent == Intent.LOOKUP
    # record-type words are a hint, never an intent: CR and incident questions get the same intent
    assert analyze_query("what happened in CR 71862").intent == Intent.LOOKUP
    assert analyze_query("what happened in incident 1710304").intent == Intent.LOOKUP
    assert analyze_query("any CRs for the Greencastle DC").intent == Intent.GENERAL
    assert analyze_query("change requests for SAP").record_types == [DocType.CHANGE]
    assert analyze_query("rollback of the payments release").intent == Intent.CHANGE_CORRELATION


def test_lone_number_is_a_ticket_only_on_its_own():
    assert analyze_query("1710304").record_numbers == ["1710304"]
    assert analyze_query("summarise 1710304").record_numbers == ["1710304"]
    assert not analyze_query("PO 4502229286 stuck").record_numbers
    assert not analyze_query("error 503").record_numbers
    assert not extract_refs("1710304")  # tool-argument semantics unchanged (parse_one handles bare digits)


def test_time_window_priority_and_status():
    now = datetime(2026, 10, 30, tzinfo=UTC)
    a = analyze_query("open P1 incidents in the last 7 days", now=now)
    assert a.filters.updated_after == datetime(2026, 10, 23, tzinfo=UTC)
    assert a.filters.priorities == ["1"]
    assert set(a.filters.statuses) >= {"logged", "active", "waiting_for_customer"}


def test_vague_question_requests_clarification():
    a = analyze_query("help")
    assert a.needs_clarification and a.clarification_question


def test_acronyms_expanded():
    assert "database" in analyze_query("db failover sop").expansions


# ---------------- search ----------------

def test_exact_id_lookup():
    s, _ = searcher()
    hits = s.get_records(["INC-10234"])
    assert [h.doc.record_id for h in hits] == ["INC-10234"]
    assert hits[0].matched_by == ["id"]


def test_lookup_by_bare_number_across_types():
    s, _ = searcher()
    assert [h.doc.record_id for h in s.get_records([], ["3301"])] == ["CHG-3301"]


def test_known_error_filter():
    s, _ = searcher()
    hits, _ = s.search("pgbouncer pool exhaustion", SearchFilters(doc_types=[DocType.PROBLEM], known_error=True))
    assert hits and all(h.doc.known_error for h in hits)


def test_hybrid_search_finds_similar_incident():
    s, _ = searcher()
    hits, notes = s.search("checkout 502 bad gateway", SearchFilters(doc_types=[DocType.INCIDENT]))
    assert hits and hits[0].doc.record_id == "INC-10234"
    assert notes == []


def test_progressive_fallback_relaxes_filters():
    s, _ = searcher()
    f = SearchFilters(doc_types=[DocType.SOP], statuses=["closed"])  # SOPs never have a status
    hits, notes = s.search("restart pgbouncer", f)
    assert hits and hits[0].doc.doc_type == DocType.SOP
    assert "relaxed" in notes[0]


def test_nothing_relevant_returns_honest_empty():
    s, _ = searcher()
    hits, notes = s.search("quantum flux capacitor", SearchFilters())
    assert hits == []
    assert "No sufficiently relevant" in notes[-1]


def test_stale_sop_flagged():
    s, _ = searcher()
    hits, _ = s.search("VPN reset procedure", SearchFilters(doc_types=[DocType.SOP]))
    assert hits and hits[0].stale


def test_find_related():
    s, _ = searcher()
    ids = {h.doc.record_id for h in s.find_related("PRB-512")}
    assert {"INC-10234", "CHG-3301"} <= ids


def test_rrf_rewards_agreement():
    a = {"_id": "a", "_score": 1, "_source": corpus()[0].model_dump(mode="json")}
    b = {"_id": "b", "_score": 1, "_source": corpus()[1].model_dump(mode="json")}
    fused = rrf_fuse({"bm25": [a, b], "knn": [a]}, k=60)
    assert fused[0].doc.chunk_id == corpus()[0].chunk_id
    assert fused[0].score == 1.0


def test_evidence_selection_pins_ids_and_diversifies():
    s, _ = searcher()
    hits, _ = s.search("pgbouncer restart checkout 502", SearchFilters(), top_k=10)
    chosen = select_evidence(hits, Intent.TROUBLESHOOT, top_k=3, per_doc=1, token_budget=10000,
                             pinned_ids=["CHG-3301"])
    assert chosen[0].doc.record_id == "CHG-3301"
    assert {h.doc.doc_type for h in chosen} == {DocType.CHANGE, DocType.INCIDENT, DocType.SOP}
    assert len(chosen) == 3


# ---------------- recency ----------------

def _hit(rid, doc_type, relevance, *, created=None, updated=None):
    from itops_agent.models import KnowledgeDocument, SearchHit, SourceSystem
    doc = KnowledgeDocument(chunk_id=f"ivanti:{rid}#0", parent_id=f"ivanti:{rid}", source_system=SourceSystem.IVANTI,
                            doc_type=doc_type, record_id=rid, title=rid, body="x",
                            created_at=created, updated_at=updated)
    return SearchHit(doc=doc, score=relevance, relevance=relevance)


def test_recency_breaks_near_ties_in_favour_of_newer_incident():
    from datetime import timedelta
    s, _ = searcher()
    now = datetime(2026, 11, 13, tzinfo=UTC)
    old = _hit("INC-1", DocType.INCIDENT, 0.82, created=now - timedelta(days=900), updated=now - timedelta(days=1))
    new = _hit("INC-2", DocType.INCIDENT, 0.80, created=now - timedelta(days=7))
    ranked = s._apply_recency([old, new], now=now)
    # Incidents age from created_at: a recent edit to an old ticket does not make it "recent".
    assert [h.doc.record_id for h in ranked] == ["INC-2", "INC-1"]
    assert ranked[0].recency > 0.95 and 0.6 <= ranked[1].recency < 0.65
    assert old.relevance == 0.82  # gating / confidence value untouched


def test_recency_does_not_bury_a_much_better_old_match():
    from datetime import timedelta
    s, _ = searcher()
    now = datetime(2026, 11, 13, tzinfo=UTC)
    old = _hit("INC-1", DocType.INCIDENT, 0.95, created=now - timedelta(days=1500))
    new = _hit("INC-2", DocType.INCIDENT, 0.40, created=now)
    assert [h.doc.record_id for h in s._apply_recency([new, old], now=now)] == ["INC-1", "INC-2"]


def test_changes_decay_faster_and_sops_or_undated_records_do_not_decay():
    from datetime import timedelta
    s, _ = searcher()
    now = datetime(2026, 11, 13, tzinfo=UTC)
    chg = _hit("CHG-1", DocType.CHANGE, 0.9, updated=now - timedelta(days=30))
    inc = _hit("INC-1", DocType.INCIDENT, 0.9, created=now - timedelta(days=30))
    sop = _hit("SOP-1", DocType.SOP, 0.9, updated=now - timedelta(days=2000))
    undated = _hit("INC-3", DocType.INCIDENT, 0.9)
    s._apply_recency([chg, inc, sop, undated], now=now)
    assert chg.recency == 0.8 and inc.recency > chg.recency
    assert sop.recency == 1.0 and undated.recency == 1.0


def test_recency_can_be_disabled():
    from datetime import timedelta
    s, _ = searcher(recency_half_life_days_incident=0)
    now = datetime(2026, 11, 13, tzinfo=UTC)
    h = _hit("INC-1", DocType.INCIDENT, 0.9, created=now - timedelta(days=900))
    s._apply_recency([h], now=now)
    assert h.recency == 1.0
