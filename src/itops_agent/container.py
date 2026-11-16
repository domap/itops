"""Builds the production object graph from settings (AWS-backed implementations)."""

from __future__ import annotations

from functools import lru_cache

from itops_agent.agents.llm import BedrockClaude
from itops_agent.config import Settings, get_settings
from itops_agent.guardrails.bedrock_guardrail import build_guard
from itops_agent.orchestrator import Orchestrator
from itops_agent.retrieval.clients import BedrockEmbedder, BedrockReranker, OpenSearchBackend
from itops_agent.retrieval.search import HybridSearcher


def build_intent_llm(settings: Settings) -> BedrockClaude:
    """Client for the intent classifier: no refusal fallback (refusals never escalate), short timeout,
    one retry. A failure only means falling back to regex-only analysis."""
    return BedrockClaude(settings, fallback_models=[], timeout=settings.intent_timeout_s, max_retries=1)


def build_orchestrator(settings: Settings | None = None) -> Orchestrator:
    s = settings or get_settings()
    reranker = BedrockReranker(s) if s.rerank_enabled and s.rerank_model_arn else None
    searcher = HybridSearcher(s, OpenSearchBackend(s), BedrockEmbedder(s), reranker)
    return Orchestrator(s, BedrockClaude(s), searcher, build_guard(s), intent_llm=build_intent_llm(s))


@lru_cache
def get_orchestrator() -> Orchestrator:
    return build_orchestrator()
