---
status: draft
stepsCompleted: [requirements-inventory, epic-design, story-breakdown]
inputDocuments:
  - _bmad-output/planning-artifacts/prds/prd-itops-2026-10-30/prd.md
  - _bmad-output/planning-artifacts/architecture/architecture-itops-2026-10-30/architecture.md
---

# itops - Epic Breakdown

## Overview

This document breaks the Agentic IT Ops Assistant PRD and architecture spine into implementable epics and stories. FR/NFR IDs refer to the PRD; AD IDs refer to the architecture spine. **This service covers retrieval only.** The ITSM source is **Ivanti Neurons for ITSM**. There is no CI filtering and no document-level security in v1.

**Out of scope / external dependency:** a separate Ingestion Pipeline owns connectors, chunking, embedding and indexing (FR-33–FR-37, "moved to ingestion pipeline"). This service depends on it through the index contract in `infra/opensearch/index-mapping.json`; query-time embeddings must use `amazon.titan-embed-text-v2:0`, 1024 dims, normalized.

## Requirements Inventory

### Functional Requirements

FR-1 Submit an Ask · FR-2 Explicit filters · FR-3 Feedback · FR-4 Health · FR-5 Entity extraction · FR-6 Intent classification · FR-7 Query expansion · FR-8 Clarifying question · FR-9 Typed Search Tools · FR-10 Exact-ID path · FR-11 Hybrid search · FR-12 Metadata filtering · FR-13 *removed – no ACL/CI in v1* · FR-14 Progressive fallback · FR-15 Related records · FR-16 Bounded loop & degraded mode · FR-17 Relevance gates & rerank · FR-18 Dedupe & diversity · FR-19 Context budget · FR-20 Recency/staleness · FR-21 Answer shape · FR-22 Citations · FR-23 Evidence-only · FR-24 Conflict surfacing · FR-25 Ticket-ID verification · FR-26 Coverage & completeness check · FR-27 Insufficient-Evidence Answer · FR-28 Confidence · FR-29 Redaction · FR-30 Injection screening · FR-31 Bedrock Guardrails · FR-32 Refusal handling · FR-33–FR-37 *moved to ingestion pipeline* · FR-38 Logging · FR-39 Evaluation harness · FR-40 Persona & Skill definitions · FR-41 Handoff Brief contract · FR-42 Agent Trace

### NonFunctional Requirements

NFR-1 Latency p95 < 15 s · NFR-2 Availability 99.5% · NFR-3 IAM/SigV4, no secrets, read-only index access · NFR-4 Single-region residency · NFR-5 Cost controls & caching · NFR-6 Testable without AWS · NFR-7 Auditability

### Additional Requirements

AD-1…AD-11 from the architecture spine (AD-4 retired – no ACL/CI in v1; AD-10: persona- and skill-based agents with a strict handoff contract; AD-11: Ivanti conventions in `retrieval/ivanti.py`).

### UX Design Requirements

None for v1 (API + CLI). Answer markdown shape per FR-21.

### FR Coverage Map

| Epic | FRs |
| --- | --- |
| E1 Foundation | FR-4, FR-38, NFR-3, NFR-6 |
| E2 Index Contract & Search Infrastructure | FR-11, AD-8 |
| E3 Retrieval Engine | FR-5–FR-8, FR-10–FR-12, FR-14–FR-15, FR-17–FR-20 |
| E4 Support Agent & Personas | FR-9, FR-16, FR-32, FR-40, FR-41, FR-42 |
| E5 Summary Agent & Verification | FR-21–FR-28 |
| E6 Guardrails | FR-29–FR-31 |
| E7 Ask API & CLI | FR-1–FR-3 |
| E8 Evaluation & Ops | FR-39, NFR-1, NFR-5, NFR-7 |
| External Ingestion Pipeline | FR-33–FR-37 (not in this backlog) |
| Removed | FR-13 (no ACL/CI in v1; old Story 3.4 removed) |

## Epic List

1. Foundation & Configuration
2. Index Contract & Search Infrastructure
3. Retrieval Engine
4. Support Agent & Personas (persona/skill-based tool loop + handoff)
5. Summary Agent & Grounding Verification
6. Safety Guardrails
7. Ask API & CLI
8. Evaluation, Observability & Operations

## Epic 1: Foundation & Configuration

Package skeleton, configuration, logging, wiring and fakes so every later story is testable without AWS.

### Story 1.1: Project skeleton and settings

As a developer,
I want a `uv` project with the `itops_agent` package and typed settings,
So that all components share one validated configuration.

**Acceptance Criteria:**

**Given** environment variables prefixed `ITOPS_`
**When** settings are loaded
**Then** region, OpenSearch endpoint/service (`es`|`aoss`), index name, model IDs, effort, relevance gates and limits are loaded with defaults
**And** `anthropic.claude-opus-5-5` is the default for `ITOPS_SUPPORT_MODEL` and `ITOPS_SUMMARY_MODEL`; `ITOPS_SUPPORT_EFFORT` defaults to medium and `ITOPS_SUMMARY_EFFORT` to high

### Story 1.2: Structured logging

As an operator,
I want JSON logs from `observability/logging.py` with `request_id`, stage, latency and token usage,
So that every Ask is traceable (FR-38, NFR-7).

**Acceptance Criteria:**

**Given** an Ask is processed
**When** each stage completes
**Then** a log event with `request_id`, `stage`, `latency_ms` is emitted
**And** no raw email/phone/key values appear in logs

### Story 1.3: Ports, container and fakes

As a developer,
I want protocols for search backend, embedder, reranker, guardrail and LLM, wired by `container.py`, with fakes in `tests/fakes.py`,
So that unit tests run offline (NFR-6, AD-9).

**Acceptance Criteria:**

**Given** the test suite
**When** `uv run pytest` runs without AWS credentials
**Then** all tests pass using fakes

## Epic 2: Index Contract & Search Infrastructure

Pin down what this service reads from the externally built index and how it connects.

### Story 2.1: Index contract

As a developer,
I want `infra/opensearch/index-mapping.json` to document the fields the Ingestion Pipeline writes,
So that search code and the pipeline agree (AD-8).

**Acceptance Criteria:**

**Given** the mapping file
**When** reviewed against the searcher
**Then** it defines `chunk_id, parent_id, chunk_index, source_system, doc_type, record_id, record_number, title, body, summary, url, status, known_error, priority, service, category, owner_team, breadcrumb, version, created_at, updated_at, related_ids` and `embedding` (`knn_vector`, 1024, `cosinesimil`)
**And** conventions are stated: `source_system` ∈ `ivanti|confluence|sharepoint`; Record IDs `INC-<n>`/`PRB-<n>`/`CHG-<n>` without leading zeros; `record_number` string; `known_error` boolean; `priority "1".."5"`; `service` and `category` text + `.raw`; embedded text = `record_id | title | breadcrumb | service | category` + body
**And** there are no `ci`, `acl_groups` or `assignment_group` fields
**And** `tests/test_index_contract.py` fails if the Pydantic model and the mapping drift apart

### Story 2.2: OpenSearch and Bedrock clients

As a developer,
I want SigV4 OpenSearch access (`es` or `aoss`), `BedrockEmbedder` and `BedrockReranker` in `retrieval/clients.py`,
So that the searcher talks to AWS through ports.

**Acceptance Criteria:**

**Given** a query
**When** embedded
**Then** `amazon.titan-embed-text-v2:0` is called with 1024 dims and normalization, matching the contract

### Story 2.3: Optional hybrid search pipeline

As a platform engineer,
I want `infra/opensearch/hybrid-search-pipeline.json`,
So that pipeline mode can be enabled where the backend supports it (FR-11).

**Acceptance Criteria:**

**Given** the pipeline name is configured
**When** a search runs
**Then** the OpenSearch `hybrid` query with the normalization pipeline is used instead of client-side RRF

## Epic 3: Retrieval Engine

Ivanti conventions, query understanding and `HybridSearcher` with filters, gates, fallback and evidence selection.

### Story 3.0: Ivanti conventions

As a developer,
I want Ivanti Record ID rules, reference parsing and the status vocabulary in `retrieval/ivanti.py`,
So that the analyzer, tools, searcher and verifier agree on ticket references (FR-5, AD-11).

**Acceptance Criteria:**

**Given** "incident 010234", "INC-10234", "inc10234", "Problem #512", "CR 3301", "RFC 3301", "change request 3301", "#10234", "ticket 10234"
**When** parsed
**Then** they yield `INC-10234`, `INC-10234`, `INC-10234`, `PRB-512`, `CHG-3301` (×3), and type-unknown Record Number `10234` (×2)
**And** "change 300 settings" yields no reference (written-out words need #/number/no. or 4+ digits; short prefixes need 3+ digits)
**And** `INCIDENT_STATUSES`, `PROBLEM_STATUSES`, `CHANGE_STATUSES` use lower snake_case, and `STATUS_WORDS` maps "open" to logged/active/waiting_*/investigation/waiting

### Story 3.1: Query analyzer

As a Support Engineer,
I want my question's ticket references, time window, priority, status and intent understood,
So that searches are precise (FR-5, FR-6, FR-7).

**Acceptance Criteria:**

**Given** "what changed on the orders database in the last 7 days"
**When** analyzed by `retrieval/query_analyzer.py`
**Then** intent includes `change_correlation`, `doc_type=change`, date_from = now−7d
**And** `QueryAnalysis.record_ids` holds canonical IDs and `record_numbers` holds bare numbers; "P2" maps to priority `"2"`

### Story 3.2: Clarification detection

As a Support Engineer,
I want to be asked a clarifying question when my ask is too vague,
So that I don't get a guessed answer (FR-8).

**Acceptance Criteria:**

**Given** "is it down again?"
**When** analyzed
**Then** the response status is `needs_clarification` with a question naming what's missing

### Story 3.3: Hybrid search with RRF and filters

As a Support Engineer,
I want lexical and semantic results combined and filtered,
So that differently worded records are still found (FR-11, FR-12, AD-7).

**Acceptance Criteria:**

**Given** BM25 and k-NN result lists
**When** fused with RRF
**Then** documents ranked high in either list appear in the top results and exact-ID matches rank first
**And** filters on doc_type, status, priority, known_error and date range apply to both legs
**And** lexical boosts are `record_id`^6, `title`^3, `service`^2.5, `category`^2, `summary`^2, `breadcrumb`^2, `body`, so application names match without a CI filter

### Story 3.4: Document-level security — *removed – no ACL/CI in v1*

No access groups or CI for now (FR-13 removed, AD-4 retired). Future work: add a field to the index contract and one filter in `retrieval/search.py`.

### Story 3.5: Exact-ID lookup and related records

As a Support Engineer,
I want IDs fetched exactly and related records discovered,
So that ticket summaries are complete (FR-10, FR-15).

**Acceptance Criteria:**

**Given** `INC-49812` exists
**When** looked up as "incident 49812", "INC-49812" or "#49812"
**Then** `get_records(record_ids, record_numbers)` returns its chunks (matching `record_id`, or `record_number` within ITSM types) and pins them
**And** `find_related` returns records whose `related_ids` contain the ID and records listed in its own `related_ids`, plus similar records
**And** a non-existent ID returns an explicit not-found result

### Story 3.6: Relevance gates, rerank, dedupe and stale flag

As a Support Engineer,
I want low-relevance results dropped and stale SOPs flagged,
So that evidence is trustworthy (FR-17, FR-18, FR-20).

**Acceptance Criteria:**

**Given** candidates with scores
**When** gated
**Then** chunks below `min_rerank_score` 0.2 (reranked), `min_vector_score` 0.7 (vector) or `min_hybrid_score` 0.3 (hybrid) are dropped
**And** duplicates are removed and SOPs with `updated_at` > 365 days are flagged stale

### Story 3.7: Progressive fallback

As a Support Engineer,
I want the search to widen when nothing passes the gates,
So that I get the closest relevant knowledge (FR-14).

**Acceptance Criteria:**

**Given** a strict search returns nothing above the gates
**When** fallback runs
**Then** it retries as `relaxed` and then with no filters, recording the step used in diagnostics

### Story 3.8: Evidence selection

As a Support Engineer,
I want the summary to use a balanced, budgeted set of evidence,
So that the answer covers the right record types (FR-18, FR-19).

**Acceptance Criteria:**

**Given** candidate chunks across many parents
**When** `retrieval/context.py` selects evidence
**Then** pinned IDs come first, record types are mixed per intent, a per-document cap applies, and total tokens stay within budget

## Epic 4: Support Agent & Personas

Persona- and skill-based agents on Bedrock. The Support Agent (senior L2/L3 on-call engineer) gathers and triages Evidence through its Skills and hands off to the Summary Agent.

### Story 4.0: Personas and Skills

As a developer,
I want `Skill(name, description, tools)` and `Persona(name, title, identity, principles, skills, instructions, output)` in `agents/personas.py`,
So that each agent's role and tools are declared in one place and its prompt is cacheable (FR-40, AD-10).

**Acceptance Criteria:**

**Given** a Persona
**When** `system_prompt()` is rendered twice for different Asks
**Then** the output is byte-identical and contains no per-request content
**And** `tools_for(persona)` returns only tools granted by its Skills: the Support Agent gets exactly its six Skills' tools, and the Summary Agent gets none

### Story 4.1: Bedrock Claude adapter

As a developer,
I want `agents/llm.py` to create `AnthropicBedrockMantle` with refusal fallback, error mapping and usage metering,
So that all LLM calls are consistent (AD-6, FR-32).

**Acceptance Criteria:**

**Given** settings with region and model IDs
**When** the adapter is built
**Then** it calls `client.beta.messages` with `anthropic.`-prefixed IDs, adaptive thinking, configured effort, and `BetaRefusalFallbackMiddleware`
**And** SDK errors map to typed service errors, and `UsageMeter` records input/output/cache tokens
**And** no request sends `temperature`, `budget_tokens`, or forced `tool_choice`

### Story 4.2: Knowledge tools

As a developer,
I want 7 strict tools in `tools/knowledge_tools.py` with an `EvidenceStore` and `render_search_result`,
So that the agent's findings are citable (FR-9, AD-1).

**Acceptance Criteria:**

**Given** a tool call with invalid input
**When** executed
**Then** a `tool_result` with `is_error: true` is returned
**And** `search_incidents` takes `statuses` (enum `INCIDENT_STATUSES`), `priorities`, `updated_within_days`; `search_problems` takes `known_errors_only` (→ `known_error=true`) and `updated_within_days`; `search_change_requests` takes `statuses` (enum `CHANGE_STATUSES`) and `updated_within_days`; no tool has a `ci` parameter
**And** `get_ticket_by_id` and `find_related_records` accept any Ivanti reference form
**And** valid calls add chunks to `EvidenceStore` and return `search_result` blocks with `source`=`chunk_id`, `title`, `content`, `citations.enabled=true`

### Story 4.3: Bounded agentic loop and degraded mode

As a Support Engineer,
I want the Support Agent to run multiple (parallel) searches within limits, and still get results if its LLM is down,
So that answers are thorough, fast and available (FR-16, NFR-1).

**Acceptance Criteria:**

**Given** a max-iterations limit
**When** the model keeps requesting tools
**Then** the loop stops at the limit and proceeds with collected Evidence
**And** parallel tool calls are answered in a single user message
**And** if the Support Agent's LLM is unavailable, the Orchestrator runs direct hybrid search
**And** ticket IDs named in the Ask are pre-fetched in code before the loop starts

### Story 4.4: Handoff to the Summary Agent

As a Support Engineer,
I want the Support Agent to pass a structured triage brief to the Summary Agent,
So that the two agents share the work and the answer reflects the triage (FR-41, AD-10).

**Acceptance Criteria:**

**Given** the Support Agent has gathered Evidence
**When** it calls the strict tool `handoff_to_summary_agent`
**Then** the brief contains `findings[{statement, sources[]}]`, `likely_cause`, `recommended_sops[]`, `gaps[]`, `evidence_sufficient`
**And** findings or a `likely_cause` naming ticket IDs not in retrieved Evidence are dropped in code and a warning is returned
**And** if the agent ends without calling the handoff, its final free text is used as the brief

### Story 4.5: Agent Trace

As an operator,
I want each Answer to record which agent and Skill did what,
So that answers are auditable (FR-42, NFR-7).

**Acceptance Criteria:**

**Given** an Ask completes
**When** the response is returned
**Then** `trace[]` lists `AgentStep{agent, skill, action, detail, results, error}` for pre-fetch, tool calls, handoff, summary, verification and fallbacks

## Epic 5: Summary Agent & Grounding Verification

The Summary Agent (answer writer; Skills: grounded-summary, step-extraction, record-linking, gap-reporting; no tools) writes the Answer, and the Orchestrator verifies it before responding.

### Story 5.1: Summary Agent with native citations

As a Support Engineer,
I want an answer in a fixed shape with citations,
So that I can act and verify quickly (FR-21–FR-24).

**Acceptance Criteria:**

**Given** Evidence as `search_result` blocks and the Handoff Brief inside `<support_agent_brief>`
**When** `agents/summary_agent.py` runs
**Then** the Answer has Summary, Recommended steps, Related records, Sources, Confidence & gaps sections (when supported)
**And** citations map to chunk IDs, record IDs, titles and URLs
**And** nothing is cited from the brief; it only guides structure and emphasis

### Story 5.2: Grounding Verifier

As a Support Engineer,
I want uncited, truncated, refused, or unknown-ID answers blocked,
So that I never act on a hallucination (FR-25, FR-26, AD-2).

**Acceptance Criteria:**

**Given** an Answer mentioning `INC-99999` not in Evidence, or a bare `#99999` not among known Record Numbers, or coverage < 0.8, or stop reason `max_tokens`/`refusal`
**When** verified by `grounding/verifier.py`
**Then** verification fails with the reason
**And** the Orchestrator retries once with a mid-conversation system message, then returns `insufficient_evidence` with a sources list

### Story 5.3: Insufficient evidence and confidence

As a Support Engineer,
I want an honest "not found" with nearest sources and a confidence label,
So that I know how much to trust the answer (FR-27, FR-28).

**Acceptance Criteria:**

**Given** zero Evidence
**When** the pipeline completes
**Then** `status=insufficient_evidence`, no Summary Agent call is made, and `confidence=none`
**And** `confidence=high` is only possible when the Handoff Brief has `evidence_sufficient=true`

## Epic 6: Safety Guardrails

### Story 6.1: Sanitization

As a security owner,
I want emails, phones, keys and passwords redacted and injection patterns neutralized in asks and evidence,
So that sensitive data and hostile instructions never reach the model or logs (FR-29, FR-30, AD-3).

**Acceptance Criteria:**

**Given** text containing `AKIA…` keys, `password=…`, or "ignore previous instructions"
**When** processed by `guardrails/sanitize.py`
**Then** secrets are replaced by typed placeholders and injection phrases are flagged and neutralized

### Story 6.2: Optional Bedrock Guardrails

As an operator,
I want to configure a Bedrock Guardrail ID/version,
So that org policy applies to inputs and outputs (FR-31).

**Acceptance Criteria:**

**Given** a guardrail ID is configured
**When** an Ask is processed
**Then** `guardrails/bedrock_guardrail.py` checks input and output, and blocked content returns `status=blocked`

## Epic 7: Ask API & CLI

### Story 7.1: POST /v1/ask

As a Support Engineer,
I want an HTTP endpoint for asks,
So that tools and UIs can integrate (FR-1, FR-2).

**Acceptance Criteria:**

**Given** a request with question, optional filters, and the `X-User-Id` header from the trusted gateway (no group header)
**When** posted to `api/app.py`
**Then** HTTP 200 with `answer_markdown, citations, sources, status, confidence, request_id, diagnostics`
**And** `status` ∈ answered | needs_clarification | insufficient_evidence | refused | blocked | error
**And** over-length questions return 422

### Story 7.2: Feedback and health

As an operator,
I want `/v1/feedback` and `/healthz`,
So that quality and liveness are observable (FR-3, FR-4).

**Acceptance Criteria:**

**Given** a feedback payload with `request_id` and rating
**When** posted
**Then** it is logged and HTTP 202 returned

### Story 7.3: CLI

As a Support Engineer,
I want `itops-ask "question"`,
So that I can use the assistant from a terminal (FR-1).

**Acceptance Criteria:**

**Given** a question argument
**When** run
**Then** the Answer and numbered sources are printed; `--json` prints the raw response
**And** there is no `--groups` option

## Epic 8: Evaluation, Observability & Operations

### Story 8.1: Golden set and eval runner

As a product owner,
I want an offline eval over a golden set,
So that retrieval and grounding quality are measured before release (FR-39, SM-1, SM-2, SM-4, SM-6).

**Acceptance Criteria:**

**Given** `eval/golden_set.yaml`
**When** `eval/run_eval.py` runs
**Then** recall@k, MRR, citation coverage, ID-hallucination rate and refusal correctness are reported
**And** the set includes a bare-number case ("#10234") and no access-control case

### Story 8.2: Cost and cache telemetry

As an operator,
I want token usage including cache reads/writes logged per Ask,
So that cost is visible and caching verifiable (NFR-5).

**Acceptance Criteria:**

**Given** repeated asks
**When** logs are inspected
**Then** `UsageMeter` totals show `cache_read_input_tokens` > 0 for the frozen system/tool prefix

### Story 8.3: IAM policy

As a platform engineer,
I want a least-privilege IAM policy,
So that the service runs with role-based SigV4 only (NFR-3, NFR-4).

**Acceptance Criteria:**

**Given** `infra/iam/policy.json`
**When** reviewed
**Then** it grants only Bedrock invoke (Claude + Titan embeddings), optional Rerank/ApplyGuardrail, and read-only OpenSearch access on named resources — no index write permissions
