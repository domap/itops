# OpenSearch skill policy (development time)

How BMAD agents and AI coding agents in this repo use the AWS `amazon-opensearch-service` skill
(Agent Toolkit for AWS, `aws-data-analytics` plugin). Reference: `docs/reference/aws-opensearch-skill.md`.

## What the skill is for here
A **design and development aid** for the people and coding agents building this service. It is
**not** a runtime component. The Support Agent keeps its own narrow, read-only tools in
`tools/knowledge_tools.py`; never give a runtime agent the AWS MCP Server or `call_aws`.

## When to load it
Load the skill (on demand, not up front) when the work touches any of:
- `infra/opensearch/` — index mapping, analyzers/synonyms, k-NN settings, hybrid search pipeline.
- `retrieval/search.py`, `retrieval/clients.py` — query DSL, hybrid/RRF, k-NN filtering, SigV4.
- Choosing between `rrf` and `pipeline` hybrid modes, or adopting OpenSearch-native RRF
  (`score-ranker-processor`, OpenSearch 2.19+). Confirm the target domain's version first.
- Domain/collection sizing, version upgrades, fine-grained access control, monitoring.
- Bedrock connectors for embeddings or rerank, if moved into OpenSearch.

Capabilities used: **Search** and **Operations**. Migration, Log analytics and Trace analytics are
out of scope for this service.

## Rules that override the skill's suggestions
The skill gives general best practice; this project's contracts win when they conflict.
1. **Retrieval only.** The ingestion pipeline owns indexing, chunking and embedding. Don't add
   ingest pipelines, bulk loaders or write paths here. Index-contract changes are agreed with the
   ingestion team and updated in `infra/opensearch/index-mapping.json`, `models.py` and
   `tests/test_index_contract.py` together.
2. **Keep the product rules in code**: exact ticket lookup, relevance gates, filter relaxation
   with a note, stale-SOP flag (see `docs/project-context.md`, anti-hallucination rule 7).
   Moving fusion into OpenSearch is fine; moving these is not.
3. **Embedding contract is fixed**: Titan Text Embeddings V2, 1024 dims, normalized, `cosinesimil`,
   faiss HNSW. Changing the engine or dimensions requires a re-index by the ingestion pipeline.
4. **Tests stay offline.** Any new OpenSearch feature gets matching behaviour in `tests/fakes.py`.

## Safety rules for running operations
- Use **least-privilege, non-production** credentials (e.g. `AWS_PROFILE=itops-dev`). Read-only
  for exploration (`describe-domain`, `_cat`, `_mapping`, `_search` on test data).
- **Ask the user before** any create/update/delete: domains, collections, indexes, pipelines,
  IAM roles, access policies, network settings. Never run them against production.
- Don't send real Ivanti/Confluence/SharePoint content containing PII to the model. Prefer the
  synthetic corpus in `tests/fakes.py` or a sanitized dev index.
- Record any infrastructure change as code (`infra/`) and in the LLD; no click-ops left undocumented.
