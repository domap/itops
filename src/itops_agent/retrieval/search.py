"""Hybrid retrieval over the itops-knowledge index.

Pipeline per query:
  1. exact Ivanti record lookup (canonical id INC-/PRB-/CHG-, or bare number)
  2. BM25 (field-boosted multi_match) and k-NN (Titan V2 embeddings), both with
     the same metadata filters
  3. fusion: client-side Reciprocal Rank Fusion, or OpenSearch hybrid query +
     normalization pipeline
  4. optional Bedrock rerank
  5. relevance gate, recency boost (re-sort), per-document dedupe, staleness flag
  6. progressive fallback: strict filters -> relaxed filters -> no filters
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from itops_agent.config import Settings
from itops_agent.models import DocType, KnowledgeDocument, SearchFilters, SearchHit
from itops_agent.observability.logging import get_logger
from itops_agent.retrieval.clients import Embedder, Reranker, SearchBackend

log = get_logger(__name__)

# Ivanti Service and Category often carry the application name the engineer types.
LEXICAL_FIELDS = ["record_id^6", "title^3", "service^2.5", "category^2", "summary^2", "breadcrumb^2", "body"]
SOURCE_EXCLUDES = ["embedding"]


def filter_clauses(filters: SearchFilters) -> list[dict[str, Any]]:
    clauses: list[dict[str, Any]] = []
    if filters.doc_types:
        clauses.append({"terms": {"doc_type": [d.value for d in filters.doc_types]}})
    if filters.source_systems:
        clauses.append({"terms": {"source_system": [s.value for s in filters.source_systems]}})
    if filters.statuses:
        clauses.append({"terms": {"status": filters.statuses}})
    if filters.priorities:
        clauses.append({"terms": {"priority": filters.priorities}})
    if filters.known_error is not None:
        clauses.append({"term": {"known_error": filters.known_error}})
    date_range: dict[str, str] = {}
    if filters.updated_after:
        date_range["gte"] = filters.updated_after.isoformat()
    if filters.updated_before:
        date_range["lte"] = filters.updated_before.isoformat()
    if date_range:
        clauses.append({"range": {"updated_at": date_range}})
    return clauses


def lexical_query(text: str, expansions: list[str], clauses: list[dict[str, Any]]) -> dict[str, Any]:
    should: list[dict[str, Any]] = [
        {"multi_match": {"query": text, "fields": LEXICAL_FIELDS, "type": "best_fields",
                         "fuzziness": "AUTO", "prefix_length": 2}},
        {"match_phrase": {"body": {"query": text, "slop": 3, "boost": 2}}},
    ]
    should += [{"multi_match": {"query": e, "fields": LEXICAL_FIELDS, "boost": 0.5}} for e in expansions]
    return {"bool": {"should": should, "minimum_should_match": 1, "filter": clauses}}


def knn_query(vector: list[float], k: int, clauses: list[dict[str, Any]]) -> dict[str, Any]:
    # Efficient (pre-)filtering is supported by the faiss / lucene engines.
    spec: dict[str, Any] = {"vector": vector, "k": k}
    if clauses:
        spec["filter"] = {"bool": {"filter": clauses}}
    return {"knn": {"embedding": spec}}


def _doc(hit: dict[str, Any]) -> KnowledgeDocument:
    return KnowledgeDocument.model_validate(hit["_source"])


def rrf_fuse(ranked_lists: dict[str, list[dict[str, Any]]], k: int) -> list[SearchHit]:
    """Reciprocal Rank Fusion. Score normalised so rank-1-in-every-list == 1.0."""
    fused: dict[str, SearchHit] = {}
    raw: dict[str, float] = {}
    for name, hits in ranked_lists.items():
        for rank, hit in enumerate(hits, start=1):
            cid = hit["_id"]
            if cid not in fused:
                fused[cid] = SearchHit(doc=_doc(hit), score=0.0)
                raw[cid] = 0.0
            raw[cid] += 1.0 / (k + rank)
            fused[cid].matched_by.append(name)
            if name == "bm25":
                fused[cid].lexical_rank = rank
            elif name == "knn":
                fused[cid].vector_rank = rank
                fused[cid].vector_score = float(hit.get("_score") or 0.0)
    max_possible = len(ranked_lists) / (k + 1)
    for cid, hit in fused.items():
        hit.score = round(raw[cid] / max_possible, 4)
    return sorted(fused.values(), key=lambda h: h.score, reverse=True)


class HybridSearcher:
    def __init__(
        self,
        settings: Settings,
        backend: SearchBackend,
        embedder: Embedder,
        reranker: Reranker | None = None,
    ) -> None:
        self.s = settings
        self.backend = backend
        self.embedder = embedder
        self.reranker = reranker if settings.rerank_enabled else None

    # ---------- exact lookups ----------
    def get_records(self, record_ids: list[str], record_numbers: list[str] | None = None) -> list[SearchHit]:
        """Exact lookup by canonical id (INC-10234) and/or bare Ivanti number (any record type)."""
        record_numbers = record_numbers or []
        if not record_ids and not record_numbers:
            return []
        should: list[dict[str, Any]] = []
        if record_ids:
            should.append({"terms": {"record_id": [r.upper() for r in record_ids]}})
        if record_numbers:
            should.append({"bool": {"filter": [
                {"terms": {"record_number": record_numbers}},
                {"terms": {"doc_type": [DocType.INCIDENT.value, DocType.PROBLEM.value, DocType.CHANGE.value]}}]}})
        body = {
            "size": 10 * (len(record_ids) + len(record_numbers)),
            "_source": {"excludes": SOURCE_EXCLUDES},
            "query": {"bool": {"should": should, "minimum_should_match": 1}},
            "sort": [{"record_id": "asc"}, {"chunk_index": "asc"}],
        }
        res = self.backend.search(self.s.opensearch_index, body)
        hits = [SearchHit(doc=_doc(h), score=1.0, relevance=1.0, matched_by=["id"])
                for h in res["hits"]["hits"]]
        return self._mark_stale(hits)

    def get_chunks(self, parent_ids: list[str]) -> dict[str, list[KnowledgeDocument]]:
        """Every chunk of each record (by parent_id), in chunk_index order. One query for all records."""
        if not parent_ids:
            return {}
        body = {
            "size": min(10000, self.s.max_chunks_per_record * len(parent_ids)),  # default max_result_window
            "_source": {"excludes": SOURCE_EXCLUDES},
            "query": {"bool": {"filter": [{"terms": {"parent_id": parent_ids}}]}},
            "sort": [{"parent_id": "asc"}, {"chunk_index": "asc"}],
        }
        res = self.backend.search(self.s.opensearch_index, body)
        out: dict[str, list[KnowledgeDocument]] = {}
        for h in res["hits"]["hits"]:
            doc = _doc(h)
            out.setdefault(doc.parent_id, []).append(doc)
        for chunks in out.values():
            chunks.sort(key=lambda d: d.chunk_index)
        return out

    def find_related(self, record_id: str, limit: int = 10) -> list[SearchHit]:
        """Records linked to this id in either direction (Ivanti relationships:
        incident <-> problem <-> change), via the `related_ids` field."""
        rid = record_id.upper()
        own_links = sorted({r for h in self.get_records([rid]) for r in h.doc.related_ids})
        should: list[dict[str, Any]] = [{"term": {"related_ids": rid}}]
        if own_links:
            should.append({"terms": {"record_id": own_links}})
        body = {
            "size": limit * 2,
            "_source": {"excludes": SOURCE_EXCLUDES},
            "query": {"bool": {"should": should, "minimum_should_match": 1,
                               "must_not": [{"term": {"record_id": rid}}]}},
        }
        res = self.backend.search(self.s.opensearch_index, body)
        hits = [SearchHit(doc=_doc(h), score=0.9, relevance=0.9, matched_by=["related"])
                for h in res["hits"]["hits"]]
        return self._dedupe(self._mark_stale(hits), self.s.max_chunks_per_doc)[:limit]

    # ---------- hybrid ----------
    def _hybrid_once(self, text: str, expansions: list[str], filters: SearchFilters) -> list[SearchHit]:
        clauses = filter_clauses(filters)
        n = self.s.candidate_pool
        vector = self.embedder.embed(text)
        if self.s.hybrid_mode == "pipeline":
            body = {
                "size": n,
                "_source": {"excludes": SOURCE_EXCLUDES},
                "query": {"hybrid": {"queries": [lexical_query(text, expansions, clauses),
                                                 knn_query(vector, n, clauses)]}},
            }
            res = self.backend.search(self.s.opensearch_index, body,
                                      params={"search_pipeline": self.s.hybrid_search_pipeline})
            return [SearchHit(doc=_doc(h), score=float(h["_score"]), matched_by=["hybrid"])
                    for h in res["hits"]["hits"]]

        lex = self.backend.search(self.s.opensearch_index, {
            "size": n, "_source": {"excludes": SOURCE_EXCLUDES},
            "query": lexical_query(text, expansions, clauses)})
        vec = self.backend.search(self.s.opensearch_index, {
            "size": n, "_source": {"excludes": SOURCE_EXCLUDES}, "query": knn_query(vector, n, clauses)})
        return rrf_fuse({"bm25": lex["hits"]["hits"], "knn": vec["hits"]["hits"]}, self.s.rrf_k)

    def _rerank(self, query: str, hits: list[SearchHit]) -> list[SearchHit]:
        if not self.reranker or not hits:
            return hits
        try:
            texts = [f"{h.citation_title}\n{h.doc.body}" for h in hits]
            ranked = self.reranker.rerank(query, texts, top_n=len(hits))
        except Exception as exc:  # rerank is an optimisation, never a hard dependency
            log.warning("rerank_failed", error=str(exc))
            return hits
        out = []
        for idx, score in ranked:
            hit = hits[idx]
            hit.relevance = score
            hit.score = score
            hit.matched_by.append("rerank")
            out.append(hit)
        return out

    def _relevant(self, hit: SearchHit) -> bool:
        if hit.relevance is not None:
            threshold = self.s.min_rerank_score if "rerank" in hit.matched_by else self.s.min_vector_score
            return hit.relevance >= threshold
        if "hybrid" in hit.matched_by:
            # Pipeline mode: min-max normalised combined score in 0..1.
            return hit.score >= self.s.min_hybrid_score
        if hit.vector_score is not None and hit.vector_score >= self.s.min_vector_score:
            return True
        # Lexical-only matches are kept only when they rank near the top.
        return hit.lexical_rank is not None and hit.lexical_rank <= 10

    @staticmethod
    def _dedupe(hits: list[SearchHit], per_doc: int) -> list[SearchHit]:
        seen: dict[str, int] = {}
        out = []
        for h in hits:
            count = seen.get(h.doc.parent_id, 0)
            if count < per_doc:
                out.append(h)
                seen[h.doc.parent_id] = count + 1
        return out

    def _half_life(self, doc_type: DocType) -> float:
        return {
            DocType.INCIDENT: self.s.recency_half_life_days_incident,
            DocType.PROBLEM: self.s.recency_half_life_days_problem,
            DocType.CHANGE: self.s.recency_half_life_days_change,
            DocType.SOP: self.s.recency_half_life_days_sop,
        }[doc_type]

    def _apply_recency(self, hits: list[SearchHit], now: datetime | None = None) -> list[SearchHit]:
        """Scale each hit's rank by age and re-sort. Hits without a date are left at 1.0."""
        now = now or datetime.now(UTC)
        floor = min(max(self.s.recency_floor, 0.0), 1.0)
        for h in hits:
            half_life = self._half_life(h.doc.doc_type)
            d = h.doc
            ts = (d.created_at or d.updated_at) if d.doc_type == DocType.INCIDENT else (d.updated_at or d.created_at)
            if half_life <= 0 or ts is None:
                continue
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=UTC)
            age_days = max((now - ts).total_seconds() / 86400, 0.0)
            h.recency = round(floor + (1 - floor) * 0.5 ** (age_days / half_life), 4)
        return sorted(hits, key=lambda h: h.rank_key, reverse=True)

    def _mark_stale(self, hits: list[SearchHit]) -> list[SearchHit]:
        cutoff = datetime.now(UTC) - timedelta(days=self.s.sop_stale_days)
        for h in hits:
            ts = h.doc.updated_at
            if h.doc.doc_type == DocType.SOP and ts is not None:
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=UTC)
                h.stale = ts < cutoff
        return hits

    def search(self, text: str, filters: SearchFilters,
               expansions: list[str] | None = None, top_k: int | None = None) -> tuple[list[SearchHit], list[str]]:
        """Returns (hits, notes). Notes explain any filter relaxation to the engineer."""
        expansions = expansions or []
        top_k = top_k or self.s.top_k
        notes: list[str] = []
        attempts: list[tuple[str, SearchFilters]] = [("strict", filters)]
        if filters != filters.relaxed():
            attempts.append(("relaxed", filters.relaxed()))
        if filters.doc_types or filters.source_systems:
            attempts.append(("any_source", SearchFilters()))

        for label, f in attempts:
            candidates = self._hybrid_once(text, expansions, f)
            candidates = self._rerank(text, candidates)
            kept = self._apply_recency([h for h in candidates if self._relevant(h)])
            kept = self._dedupe(self._mark_stale(kept), self.s.max_chunks_per_doc)
            log.info("search_attempt", attempt=label, candidates=len(candidates), kept=len(kept))
            if kept:
                if label != "strict":
                    notes.append(f"No results matched all filters; showing results with {label} filters.")
                return kept[:top_k], notes
        notes.append("No sufficiently relevant documents were found in Ivanti, Confluence or SharePoint.")
        return [], notes
