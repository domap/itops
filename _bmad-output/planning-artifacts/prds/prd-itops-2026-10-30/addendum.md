---
title: Agentic IT Ops Assistant — PRD Addendum
created: 2026-10-30
updated: 2026-10-30
---

# Addendum: Technical Choices and Rejected Alternatives

Content here informs architecture; it is not a product requirement.

## A. LLM access — Claude via Amazon Bedrock

- **Choice:** Anthropic Python SDK `anthropic[bedrock]`, client `AnthropicBedrockMantle(aws_region=...)`, wrapped in one adapter (`agents/llm.py`). Model IDs carry the `anthropic.` prefix.
- **Defaults:** `anthropic.claude-opus-5-5` for both Support Agent and Summary Agent; configurable per agent via `ITOPS_SUPPORT_MODEL` / `ITOPS_SUMMARY_MODEL` (e.g. `anthropic.claude-sonnet-5-5`, `anthropic.claude-haiku-5-5`).
- **Thinking:** adaptive (always on for Opus 5.5); depth via `output_config.effort` — `ITOPS_SUPPORT_EFFORT` (default medium), `ITOPS_SUMMARY_EFFORT` (default high).
- **Tool choice:** `auto` with `strict: true` tool schemas (forced tool choice is rejected on Opus 5.5).
- **Refusals:** server-side `fallbacks` is unavailable on Bedrock → client-side `BetaRefusalFallbackMiddleware`; requests go through `client.beta.messages`.
- **Caching:** Persona system prompts contain nothing per-request, tool lists are derived deterministically from Skills; verify via `usage.cache_read_input_tokens` (tracked by `UsageMeter`).
- **Rejected:** Bedrock Converse API, LangChain (extra abstraction over a small tool loop), Bedrock Knowledge Bases RetrieveAndGenerate (less control over hybrid ranking, ACL filters, and verification).

## B. Grounding mechanism

- **Choice:** Search Tools return Anthropic `search_result` content blocks (`source`, `title`, `content[]`, `citations.enabled=true`). The Summary Agent receives Evidence as search-result blocks; Claude emits `search_result_location` citations natively.
- **Note:** citations are incompatible with `output_config.format`, so the Answer is markdown text with citations; structure is enforced by prompt + verifier.

## C. Retrieval

- **Index:** produced by the external Ingestion Pipeline; this service only reads it via the Index Contract (`infra/opensearch/index-mapping.json`).
- **Query embeddings:** Amazon Titan Text Embeddings V2 (`amazon.titan-embed-text-v2:0`, 1024 dims, normalized) — must match the pipeline's document embeddings; the field uses `cosinesimil`.
- **Fusion:** client-side Reciprocal Rank Fusion of BM25 and k-NN lists by default — works on both managed domains and Serverless. Optional OpenSearch `hybrid` query with the normalization pipeline in `infra/opensearch/hybrid-search-pipeline.json`.
- **Relevance gates (defaults):** `min_rerank_score` 0.2, `min_vector_score` 0.7, `min_hybrid_score` 0.3.
- **Fallback:** strict → relaxed → no filters.
- **Lexical boosts:** `record_id`^6, `title`^3, `service`^2.5, `category`^2, `summary`^2, `breadcrumb`^2, `body`. Application names match through these fields; no CI filter.
- **Ivanti conventions:** `retrieval/ivanti.py` holds Record ID canonicalisation (`INC-`/`PRB-`/`CHG-` + number, no leading zeros), free-text reference parsing, and the Ivanti status vocabulary.
- **Not in v1:** CI filtering and document-level security (no ACL groups). Future: add an index field plus a filter in `retrieval/search.py`.
- **Reranking (optional):** Bedrock Rerank API (`amazon.rerank-v1:0` or `cohere.rerank-v3-5:0`).
- **Rejected:** pure vector search (misses exact IDs, error codes, hostnames).

## D. Orchestration

- **Choice:** deterministic Python Orchestrator delegating to two persona- and skill-based agents that share the work: the Support Agent (senior L2/L3 on-call engineer; gathers and triages evidence, ends with the strict `handoff_to_summary_agent` tool) and the Summary Agent (answer writer; no tools). Personas and Skills live in `agents/personas.py`; tools come only from Skills. The Orchestrator returns the response. If the Support Agent's LLM is unavailable, direct hybrid search is used.
- **Handoff Brief:** `findings[{statement, sources[]}]`, `likely_cause`, `recommended_sops[]`, `gaps[]`, `evidence_sufficient`. Findings naming ticket IDs not in Evidence are dropped in code. The brief is passed in `<support_agent_brief>` and is not citable.
- **Why personas/skills:** clear separation of duties, auditable trace (`AgentAnswer.trace`), stable cacheable prompts, and new capabilities added as Skills without touching the loop.
- **Rejected:** a single agent that searches and writes (mixes triage with answer writing, larger prompts); fully autonomous multi-agent planner or LLM router (harder to bound latency/cost).

## E. Serving and ops

- FastAPI + uvicorn; container on ECS Fargate or EKS [ASSUMPTION]; structlog JSON logs to CloudWatch; IAM task role for SigV4; user ID from the gateway header `X-User-Id` (audit/feedback only).
- Python 3.12, `uv`, `ruff` + `mypy` + `pytest`.

## F. Out of scope — Ingestion Pipeline

Connectors, chunking, document embedding, indexing, and index sizing are owned by the separate Ingestion Pipeline. Changes to the Index Contract must be coordinated with that team.
