"""Domain models shared across retrieval, agents and the API."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class SourceSystem(StrEnum):
    IVANTI = "ivanti"
    CONFLUENCE = "confluence"
    SHAREPOINT = "sharepoint"


class DocType(StrEnum):
    INCIDENT = "incident"
    PROBLEM = "problem"
    CHANGE = "change"
    SOP = "sop"


class Intent(StrEnum):
    LOOKUP = "lookup"                    # "what is incident 10234 about"
    TROUBLESHOOT = "troubleshoot"        # symptom -> similar incidents + SOPs
    HOW_TO = "how_to"                    # procedure -> SOPs
    ROOT_CAUSE = "root_cause"            # known errors / problems
    CHANGE_CORRELATION = "change_correlation"  # "what changed on X"
    STATUS = "status"                    # open/closed/state of records
    GENERAL = "general"


class KnowledgeDocument(BaseModel):
    """One indexed chunk. Mirrors infra/opensearch/index-mapping.json."""

    chunk_id: str
    parent_id: str
    chunk_index: int = 0
    source_system: SourceSystem
    doc_type: DocType
    record_id: str | None = None   # canonical Ivanti id: INC-10234 / PRB-512 / CHG-3301; empty for SOPs
    record_number: str | None = None  # raw Ivanti number ("10234")
    title: str
    body: str
    summary: str | None = None
    url: str | None = None
    status: str | None = None
    priority: str | None = None
    service: str | None = None        # Ivanti Service
    category: str | None = None       # Ivanti Category / Subcategory
    owner_team: str | None = None     # Ivanti Owner Team
    known_error: bool | None = None   # problems flagged as known errors
    breadcrumb: str | None = None  # SOP section path, e.g. "DB Runbook > Failover"
    version: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    related_ids: list[str] = Field(default_factory=list)
    embedding: list[float] | None = None


class SearchFilters(BaseModel):
    doc_types: list[DocType] = Field(default_factory=list)
    source_systems: list[SourceSystem] = Field(default_factory=list)
    statuses: list[str] = Field(default_factory=list)
    priorities: list[str] = Field(default_factory=list)
    known_error: bool | None = None
    updated_after: datetime | None = None
    updated_before: datetime | None = None

    def relaxed(self) -> SearchFilters:
        """Drop the narrowest filters but keep doc type scoping."""
        return SearchFilters(doc_types=self.doc_types, source_systems=self.source_systems)


class SearchHit(BaseModel):
    doc: KnowledgeDocument
    score: float                    # ranking score (fused or reranked)
    relevance: float | None = None  # calibrated relevance used for gating (rerank / id match)
    vector_score: float | None = None
    lexical_rank: int | None = None
    vector_rank: int | None = None
    matched_by: list[str] = Field(default_factory=list)  # "id", "bm25", "knn", "rerank"
    stale: bool = False
    # Set when the hit was expanded to its whole record: every chunk of `doc.parent_id` in chunk order
    # (`doc` stays the best-matching chunk). Empty = a single chunk, rendered on its own.
    parts: list[KnowledgeDocument] = Field(default_factory=list)
    omitted_parts: int = 0  # chunks left out because the record alone exceeded the token ceiling
    # Recency multiplier (floor..1.0) applied to ranking only, never to relevance gating or confidence.
    recency: float = 1.0

    @property
    def rank_key(self) -> float:
        """Score used to compare hits: relevance when known, otherwise the ranking score, times recency."""
        base = self.relevance if self.relevance is not None else self.score
        return base * self.recency

    @property
    def citation_title(self) -> str:
        doc = self.doc
        prefix = f"{doc.record_id}: " if doc.record_id and doc.doc_type != DocType.SOP else ""
        return f"{prefix}{doc.title}"[:300]

    @property
    def citation_source(self) -> str:
        return self.doc.url or f"{self.doc.source_system}://{self.doc.parent_id}"


class QueryAnalysis(BaseModel):
    original: str
    normalized: str
    intent: Intent
    record_ids: list[str] = Field(default_factory=list)      # canonical ids (type known)
    record_numbers: list[str] = Field(default_factory=list)  # bare numbers ("10234", no "#"), type unknown
    # Record-type words ("CR", "incident", "problem record") as a search hint; never an intent.
    record_types: list[DocType] = Field(default_factory=list)
    filters: SearchFilters = Field(default_factory=SearchFilters)
    expansions: list[str] = Field(default_factory=list)
    needs_clarification: bool = False
    clarification_question: str | None = None
    # Set by the intent classifier merge (retrieval/query_analyzer.merge_classification); the defaults
    # describe regex-only analysis.
    secondary_intents: list[Intent] = Field(default_factory=list)
    rules_intent: Intent | None = None  # the regex intent before the classifier's result was merged
    intent_source: Literal["rules", "llm"] = "rules"
    service: str | None = None
    symptom: str | None = None
    suggested_skills: list[str] = Field(default_factory=list)
    in_scope: bool = True


TimeWindow = Literal["none", "last_hour", "today", "last_24h", "last_7d", "last_30d", "last_90d", "last_year"]


class IntentClassification(BaseModel):
    """Structured output of the intent classifier (agents/intent_classifier.py). Every field is required."""

    model_config = ConfigDict(extra="forbid")

    primary_intent: Intent
    secondary_intents: list[Intent]
    service: str | None
    symptom: str | None
    time_window: TimeWindow
    in_scope: bool
    needs_clarification: bool
    clarification_question: str | None
    suggested_skills: list[str]


class UserContext(BaseModel):
    """Who is asking. Used for audit logs and feedback; no document-level filtering today.

    The API builds it only in `api/auth.py` (user_id = verified Entra `oid`). The default
    `user_id` is kept for the CLI and eval, which run in-process.
    """

    user_id: str = "anonymous"
    roles: list[str] = Field(default_factory=list)


class Citation(BaseModel):
    index: int
    title: str
    source: str
    cited_text: str
    doc_type: DocType | None = None
    record_id: str | None = None
    updated_at: datetime | None = None


class GroundingReport(BaseModel):
    citation_coverage: float
    uncited_sentences: list[str] = Field(default_factory=list)
    unknown_record_ids: list[str] = Field(default_factory=list)
    passed: bool
    reasons: list[str] = Field(default_factory=list)


class AgentStep(BaseModel):
    """One unit of work in the answer trace returned to the caller."""

    agent: str                 # "Orchestrator" | "Support Agent" | "Summary Agent"
    skill: str | None = None
    action: str
    detail: str = ""
    results: int | None = None
    error: bool = False


class AnswerStatus(StrEnum):
    ANSWERED = "answered"
    NEEDS_CLARIFICATION = "needs_clarification"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    REFUSED = "refused"
    BLOCKED = "blocked"
    ERROR = "error"


class AgentAnswer(BaseModel):
    request_id: str
    status: AnswerStatus
    question: str
    answer_markdown: str
    citations: list[Citation] = Field(default_factory=list)
    sources: list[SearchHit] = Field(default_factory=list)
    confidence: str = "low"  # high | medium | low | none
    grounding: GroundingReport | None = None
    clarification_question: str | None = None
    clarification_options: list[str] = Field(default_factory=list)  # short choices; the UI re-asks with one
    warnings: list[str] = Field(default_factory=list)
    trace: list[AgentStep] = Field(default_factory=list)
    usage: dict[str, Any] = Field(default_factory=dict)
    latency_ms: dict[str, int] = Field(default_factory=dict)
