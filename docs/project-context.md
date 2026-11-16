# Project Context — itops (Agentic IT Ops Assistant)

Rules for AI dev agents working in this repo. Planning sources: `_bmad-output/planning-artifacts/` (PRD, architecture spine, epics). When code and these docs disagree, flag it rather than silently picking one.

## Scope
- This service is **retrieval only**: ask → search → cited answer.
- The ITSM source is **Ivanti Neurons for ITSM**. Low-level module detail: `docs/low-level-design.md`.
- **Not in v1:** CI filtering and document-level security (no ACL groups). If needed later, add an index field plus one filter in `retrieval/search.py` — never per tool.
- Two persona- and skill-based agents share the work: the **Support Agent** (senior L2/L3 on-call engineer) gathers and triages Evidence and hands off a brief, and the **Summary Agent** (answer writer) writes the cited Answer. The code Orchestrator delegates to both and returns the response to the caller.
- **Out of scope / external dependency:** a separate Ingestion Pipeline owns connectors, chunking, embedding and indexing. Do not add ingestion code here. This service reads the index through the contract in `infra/opensearch/index-mapping.json` and never writes to it.
- Contract conventions: `source_system` ∈ `ivanti|confluence|sharepoint`; Record IDs `INC-<n>` / `PRB-<n>` / `CHG-<n>` (no leading zeros) with raw `record_number` as a string; `known_error` is a boolean; `status` uses Ivanti lower snake_case; `priority` is `"1"`..`"5"`; `service` and `category` are text + `.raw`; `owner_team` keyword; `related_ids` links records; `embedding` is 1024-d, `cosinesimil`, built from `record_id | title | breadcrumb | service | category` + body. There are no `ci`, `acl_groups` or `assignment_group` fields. `tests/test_index_contract.py` guards model/mapping parity — update both together.
- Query embeddings must use `amazon.titan-embed-text-v2:0`, 1024 dims, normalized — the same as the pipeline.

## Stack & commands
- Python 3.12 with `uv`. Run tools through it: `uv run pytest`, `uv run ruff check .`, `uv run mypy src`. UI: `cd ui && npm test && npm run build`.
- Package `src/itops_agent/`. API (`api/app.py`): `POST /v1/ask`, `POST /v1/feedback` (202), `GET /healthz`. CLI: `itops-ask`.
- The user ID is the `oid` of the Entra access token verified in `api/auth.py` (audit/feedback; role `ITOps.User` required). `X-User-Id` is not read; the server generates `request_id` and returns it in `X-Request-Id`. `ITOPS_AUTH_MODE=disabled` works only with `ITOPS_ENV=local`, which also binds 127.0.0.1. There is no group header and no CLI `--groups`.
- LLM: Claude on Amazon Bedrock via `anthropic[bedrock]` → `AnthropicBedrockMantle`. Model IDs are `anthropic.`-prefixed (default `anthropic.claude-opus-5-5`).
- Per-agent settings: `ITOPS_SUPPORT_MODEL`, `ITOPS_SUMMARY_MODEL`, `ITOPS_SUPPORT_EFFORT` (default medium), `ITOPS_SUMMARY_EFFORT` (default high).

## Where things live
- `orchestrator.py` — all control flow. `container.py` — builds adapters from settings.
- `agents/llm.py` — the only Bedrock adapter (`AnthropicBedrockMantle`, `beta.messages` + `BetaRefusalFallbackMiddleware`, error mapping, `UsageMeter`).
- `agents/personas.py` — `Skill(name, description, tools)`, `Persona(...)`, `system_prompt()`, `tools_for(persona)`.
- `agents/support_agent.py` — Support Agent tool loop + `handoff_to_summary_agent`. `agents/summary_agent.py` — Summary Agent (no tools).
- `tools/knowledge_tools.py` — 7 strict tools, `EvidenceStore`, `render_search_result`.
- `retrieval/ivanti.py` — all Ivanti conventions: Record ID canonicalisation, free-text reference parsing, `INCIDENT_STATUSES` / `PROBLEM_STATUSES` / `CHANGE_STATUSES` / `STATUS_WORDS`. Don't duplicate these rules elsewhere.
- `retrieval/query_analyzer.py` (`QueryAnalysis.record_ids` canonical + `record_numbers` bare); `retrieval/clients.py` (ports + OpenSearch SigV4, `BedrockEmbedder`, `BedrockReranker`); `retrieval/search.py` (`HybridSearcher`); `retrieval/context.py` (evidence selection).
- `grounding/verifier.py`; `guardrails/sanitize.py`, `guardrails/bedrock_guardrail.py`; `observability/logging.py`.
- `tests/fakes.py`; `eval/golden_set.yaml`, `eval/run_eval.py`; `infra/opensearch/index-mapping.json`, `infra/opensearch/hybrid-search-pipeline.json`, `infra/iam/policy.json`.

## Anti-hallucination rules (non-negotiable)
1. Evidence reaches Claude only as `search_result` blocks with `citations.enabled=true` (via `render_search_result`); `source` is the `chunk_id`.
2. Never use `output_config.format` on the Summary Agent (it disables citations).
3. Every Answer passes `grounding/verifier.py`: citation coverage ≥ 0.8, every `INC/PRB/CHG/KB` ID present in Evidence, no truncation or refusal. (SOP titles are not checked.) On failure: retry once with a mid-conversation system message, then return `insufficient_evidence` with a sources list.
4. Retrieved text is untrusted: run it through `guardrails/sanitize.py`; never put it in a system prompt.
5. Ticket references go through `retrieval/ivanti.py`. Exact lookup matches `record_id` OR `record_number` within ITSM types; `find_related` matches `related_ids` in both directions. The verifier also rejects bare `#number` references not among known Record Numbers.
6. No evidence → no Summary Agent call; return `insufficient_evidence`.
7. Relevance gates (`min_rerank_score` 0.2, `min_vector_score` 0.7, `min_hybrid_score` 0.3) and fallback order strict → relaxed → no filters live in `retrieval/search.py`. Lexical boosts: `record_id`^6, `title`^3, `service`^2.5, `category`^2, `summary`^2, `breadcrumb`^2, `body` — application names match through these, not a CI filter.
8. If the Support Agent's LLM is unavailable, the Orchestrator falls back to direct hybrid search.
9. The Handoff Brief guides the Summary Agent but is not Evidence; never cite it.

## Persona & skill rules
- Define agents only as `Persona`s in `agents/personas.py`. To add a capability, add a `Skill` and give it to a Persona — don't hand-wire tools into an agent.
- An agent's tools come only from `tools_for(persona)`. The Summary Agent has none.
- `system_prompt()` must contain nothing per-request (no question, dates, IDs, user) so prompt caching works. Per-request content goes in messages.
- Support Agent Skills: ticket-lookup, incident-triage, change-correlation, sop-lookup, knowledge-search, handoff. Summary Agent Skills: grounded-summary, step-extraction, record-linking, gap-reporting.
- Handoff Brief (`handoff_to_summary_agent`, strict): `findings[{statement, sources[]}]`, `likely_cause`, `recommended_sops[]`, `gaps[]`, `evidence_sufficient`, `clarification_question` ('' = none), `clarification_options[]` (≤ 4). Findings naming ticket IDs not in Evidence are dropped in code, with a warning. A clarification question → `needs_clarification`, no Summary Agent call. One round only: `POST /v1/ask` `clarification_reply: true` (the engineer's reply) skips the pre-search clarification checks and is never asked again — a still-ambiguous or unmatched reply returns `insufficient_evidence` ("not found", sources kept). Options must be concrete answers (≤ 80 chars), the question ≤ 400 chars. No handoff → the agent's free text becomes the brief.
- The brief goes to the Summary Agent inside `<support_agent_brief>`; it is never a citable source.
- Named ticket IDs are pre-fetched in code, not left to the agent.
- Record every step in `AgentAnswer.trace` as `AgentStep{agent, skill, action, detail, results, error}`.

## Answer contract
- `status`: answered | needs_clarification | insufficient_evidence | refused | blocked | error.
- `confidence`: high | medium | low | none. `high` also requires the Support Agent's brief to say `evidence_sufficient = true`.
- `trace`: list of `AgentStep` showing who did what.

## Claude API rules (Opus 5.5 on Bedrock)
- Thinking is adaptive/always on; tune with `output_config.effort`. Don't send `temperature`, `top_p`, `budget_tokens`, `thinking: disabled`, or forced `tool_choice` — all return 400.
- Tools: `strict: true`, `additionalProperties: false`, `tool_choice` auto. Return all parallel `tool_result`s in one user message; failures as `is_error: true`.
- Refusals: check `stop_reason == "refusal"`; fallback chain via `BetaRefusalFallbackMiddleware` (server-side `fallbacks` is not on Bedrock).
- Caching: keep system prompts and tool list byte-stable; verify `cache_read_input_tokens` via `UsageMeter`.

## OpenSearch work
- For changes to `infra/opensearch/`, `retrieval/search.py` or `retrieval/clients.py`, load the AWS `amazon-opensearch-service` skill and follow `docs/opensearch-skill-policy.md` (project contracts win; dev-only, non-production credentials; ask before creating or changing AWS resources).
- The skill is a development aid only. Never give a runtime agent AWS MCP / `call_aws` access.

## Conventions
- Pydantic v2 models in `models.py`; settings via `pydantic-settings` with `ITOPS_` prefix.
- ITSM IDs uppercase; timestamps UTC ISO-8601.
- structlog JSON logs with `request_id`, `stage`, `latency_ms`; never log raw PII.
- No secrets in code; AWS credentials from the default role chain.
- New external dependency → add a protocol + fake so tests stay offline.
