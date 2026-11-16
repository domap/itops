---
title: Agentic IT Ops Assistant
status: draft
created: 2026-10-30
updated: 2026-10-30
author: Pramodh
mode: headless-fast-path
inputs:
  - _bmad-output/planning-artifacts/briefs/brief-itops-2026-10-30/brief.md
---

# PRD: Agentic IT Ops Assistant
*Working title — confirm.*

## 0. Document Purpose

This PRD is for the product owner, the engineering team building the assistant, and the downstream BMAD workflows (architecture, epics & stories, dev agents). It builds on the product brief in `briefs/brief-itops-2026-10-30/`. Vocabulary is anchored in the §3 Glossary and must be used verbatim. Features are grouped in §4 with globally numbered FRs (FR-1…FR-42). FR-33–FR-37 are kept as placeholders marked "moved to ingestion pipeline" so numbering stays stable. Inferred items are tagged `[ASSUMPTION]` inline and indexed in §12. Technology choices and rejected alternatives live in `addendum.md`.

**This service covers retrieval only.** Ingestion is out of scope (see §4.8 and §7).

## 1. Vision

Support Engineers should be able to ask one question and get a short, correct, cited answer drawn from everything the organisation already knows about the problem: past incidents and how they were resolved, problem records and known errors, recent change requests, and the SOPs that tell them what to do next.

The assistant is agentic in retrieval: it decides which searches to run, in what order, and widens or narrows them until it has enough evidence. It is deliberately conservative in answering. It never states a fact it cannot cite, never invents a ticket number, and says plainly when the knowledge base does not hold the answer. Trust is the product.

## 2. Target User

### 2.1 Jobs To Be Done

- **Functional:** When a ticket lands, find similar past incidents and their fixes in seconds, not minutes.
- **Functional:** When following a procedure, get the current, correct SOP steps for my scenario.
- **Functional:** When a service breaks, learn what changed on it recently and whether a known error exists.
- **Emotional:** During a P1, feel confident the answer is real — I can click through and verify.
- **Social:** Avoid escalating to L3 for something that was already solved.

### 2.2 Non-Users (v1)

- End users / employees raising tickets (no self-service portal in v1).
- Automated systems expecting the assistant to take actions in ITSM.

### 2.3 Key User Journeys

- **UJ-1. Asha triages a login outage by finding a past fix.**
  - **Persona + context:** Asha, L1 engineer on the morning shift; a P2 arrives: "Payroll portal login fails with SSO error".
  - **Entry state:** Authenticated at the corporate gateway, which forwards her user ID; uses the CLI or internal tooling.
  - **Path:** Asks "payroll portal SSO login failing since 9am, seen this before?" → the assistant searches incidents and problems for the payroll service in hybrid mode → finds INC-41235 (resolved last month, expired SAML cert) and PRB-3310 (flagged known error).
  - **Climax:** Answer cites both records and the "SAML Certificate Renewal" SOP section, with steps.
  - **Resolution:** Asha follows the SOP and links the incident to PRB-3310.
  - **Edge case:** No similar incident exists → the assistant says so, shows the nearest SOPs, and suggests what to check.

- **UJ-2. Ravi pulls a ticket by ID.** Ravi, L2, types "summarise incident 49812 and anything related" → the reference is parsed to `INC-49812` and looked up exactly; related records found via `related_ids` (both directions) and similarity; answer cites each. Typing just "#49812" also works (matched by record number).

- **UJ-3. Meera checks what changed.** Meera, L3, asks "what changes went into the orders database in the last 7 days?" → change-request search on the service/application name (boosted `service`, `title`, `category` fields) filtered by date window → list of CHG records with status and dates, all cited.

- **UJ-4. Tom needs the right SOP.** Tom asks "how do I rotate the Kafka TLS certificate?" → SOP search across Confluence and SharePoint → two versions found; the assistant prefers the newest, flags the older one as stale (>365 days), and surfaces the conflict.

- **UJ-5. An ambiguous ask.** "Is it down again?" → the assistant asks a clarifying question (which service?) instead of guessing. "The payment issue last week" matches two unrelated incidents → after searching, it asks which one is meant, naming both, and the engineer picks one (a click asks again straight away). If the reply still matches nothing, the assistant says no matching records were found instead of asking again.

## 3. Glossary

- **Support Engineer** — L1–L3 operations staff who ask the assistant questions. Identified by a user ID (for audit and feedback only).
- **Ask** — one natural-language question submitted by a Support Engineer, optionally with conversation context.
- **Ivanti** — Ivanti Neurons for ITSM, the organisation's ITSM tool.
- **ITSM Record** — an Incident, Problem, or Change Request from Ivanti.
- **Record ID** — canonical ID of an ITSM Record: `INC-<IncidentNumber>`, `PRB-<ProblemNumber>`, `CHG-<ChangeNumber>`, no leading zeros (e.g. `INC-10234`). The raw Ivanti number is kept as **Record Number** (string).
- **Incident** — ITSM Record of type incident; an unplanned interruption.
- **Problem** — ITSM Record of type problem; root cause of one or more Incidents. A **Known Error** is a Problem with `known_error = true`.
- **Change Request (CR)** — ITSM Record of type change; a planned change (also called CR or RFC).
- **Service / Category** — Ivanti Service and Category/Subcategory of a record; used for lexical matching of application names.
- **SOP** — Standard Operating Procedure page from Confluence or SharePoint.
- **Ingestion Pipeline** — the separate, externally owned system that fetches sources, chunks, embeds and indexes them. Not part of this service.
- **Index Contract** — the field list and types in `infra/opensearch/index-mapping.json` that the Ingestion Pipeline writes and this service reads.
- **Chunk** — one indexed document in the Knowledge Index; the unit of retrieval. Carries `parent_id` pointing to its source record or page.
- **Knowledge Index** — the OpenSearch index holding all Chunks, conforming to the Index Contract.
- **Evidence** — the set of Chunks selected for an Ask and passed to the Summary Agent.
- **Citation** — a link from a span of the Answer to a specific Evidence Chunk.
- **Answer** — the final response returned to the Support Engineer, with a **status** and **confidence**.
- **Persona** — an agent's role definition: name, title, identity, principles, Skills, instructions and output expectations. Rendered into a stable system prompt.
- **Skill** — a named capability of a Persona with a description and the Search Tools it grants. An agent's tools come only from its Skills.
- **Support Agent** — Claude-driven agent with the "senior L2/L3 on-call engineer" Persona. Gathers and triages Evidence using its Skills, then hands off a Handoff Brief.
- **Search Tool** — one of the seven typed retrieval functions granted through Support Agent Skills.
- **Handoff Brief** — the structured triage result the Support Agent passes to the Summary Agent via `handoff_to_summary_agent`: findings (statement + sources), likely_cause, recommended_sops, gaps, evidence_sufficient. Guides the Summary Agent but is never a citable source.
- **Summary Agent** — Claude-driven agent with the "answer writer" Persona. Has no tools; writes the Answer from Evidence, guided by the Handoff Brief.
- **Agent Trace** — the ordered list of steps (agent, skill, action, detail, results, error) recording who did what for an Ask.
- **Grounding Verifier** — deterministic checker that validates the Answer against Evidence.
- **Orchestrator** — deterministic pipeline that sequences guardrails, agents, and verification.
- **Insufficient-Evidence Answer** — an Answer with `status = insufficient_evidence` that states the knowledge base does not support a full response, listing the closest sources.

## 4. Features

### 4.1 Ask Interface

**Description:** Support Engineers submit an Ask through a REST API (`POST /v1/ask`) or a CLI (`itops-ask`). The request carries the question, optional conversation history, and optional filters. The user ID comes from the `X-User-Id` header set by a trusted upstream gateway (used for audit and feedback only). The response is a structured Answer with citations, sources, status, confidence, and diagnostics. Realizes UJ-1…UJ-5.

#### FR-1: Submit an Ask
A Support Engineer can submit an Ask via API or CLI and receive an Answer. Realizes UJ-1–UJ-4.

**Consequences (testable):**
- `POST /v1/ask` returns HTTP 200 and a JSON body containing `answer_markdown`, `citations[]`, `sources[]`, `status`, `confidence`, `request_id`.
- `status` is one of `answered | needs_clarification | insufficient_evidence | refused | blocked | error`.
- `confidence` is one of `high | medium | low | none`.
- Questions longer than the configured limit return HTTP 422.
- The CLI prints the Answer and numbered sources to stdout.

#### FR-2: Optional explicit filters
A Support Engineer can constrain an Ask by source system, record type, status, priority, known-error flag, or date range. Explicit filters override inferred ones.

**Consequences:** Applied filters appear in diagnostics; Evidence contains only matching Chunks.

#### FR-3: Feedback capture
A Support Engineer can rate an Answer (up/down + optional comment) via `POST /v1/feedback` referencing `request_id`.

**Consequences:** Returns HTTP 202; feedback is logged with `request_id`.

#### FR-4: Health endpoint
Operators can check service liveness via `GET /healthz`.

### 4.2 Query Understanding

**Description:** Before retrieval, the Orchestrator analyses the Ask deterministically to extract entities and intent, giving the Support Agent a strong starting plan. Realizes UJ-2, UJ-3, UJ-5.

#### FR-5: Entity extraction
The system parses Ivanti ticket references into canonical Record IDs, priority (P1–P5, mapped to index values `"1"`..`"5"`), status words (mapped to the Ivanti status vocabulary, e.g. "open" → logged/active/waiting_*/investigation/waiting), and time windows ("last 7 days", "yesterday", "this week"). Reference forms: "incident 10234", "INC-10234", "inc10234", "Problem #512", "CR 3301" / "RFC 3301" / "change request 3301" (all CHG), and bare "#10234" / "ticket 10234" (type unknown → Record Number).

**Consequences (testable):**
- "incident 010234" → `INC-10234`; "RFC 3301" → `CHG-3301`; "#10234" → Record Number `10234` with no type.
- Written-out words need a marker (#, number, no.) or 4+ digits, so "change 300 settings" is not a ticket; short prefixes need 3+ digits.
- "what changed in the last 7 days" yields `doc_type=change`, date range = now−7d..now.

#### FR-6: Intent classification
The system classifies each Ask into one or more intents: `lookup`, `troubleshoot`, `how_to`, `root_cause`, `change_correlation`, `status`, or `unknown`.

**Consequences:** Intent appears in diagnostics and selects default record types and evidence mix (e.g. `how_to` → SOP; `root_cause` → Problem + Incident).

#### FR-7: Query expansion
The system expands common IT acronyms and synonyms (e.g. "SSO"↔"single sign-on", "DB"↔"database", "cert"↔"certificate") for lexical search without changing the original question.

#### FR-8: Clarifying question on ambiguity
When the Ask has no searchable content (no ID, no service, too few meaningful terms) the system returns `status = needs_clarification` with a specific question instead of searching. After searching, the Support Agent also asks instead of answering when it would otherwise have to guess: two or more unrelated records match and the answer depends on which one is meant, a key detail (store, environment, period) changes the answer, or nothing relevant was found. Its question names the candidates or the missing detail, may offer up to 4 short options (`clarification_options`), and comes with the candidate records as sources; no answer is written. Options are concrete answers the engineer can send as-is (never placeholders). Each clarification ends the request; the engineer's reply is a new Ask marked `clarification_reply: true`. One round only: a reply skips the pre-search checks and is never answered with another clarification; if the Support Agent would still ask, or nothing matches, the answer is `insufficient_evidence` ("no matching records in Ivanti, Confluence or SharePoint", with suggestions and the records found as sources). Realizes UJ-5.

### 4.3 Agentic Retrieval

**Description:** The Support Agent (Claude on Bedrock, "senior L2/L3 on-call engineer" Persona) runs a bounded tool-use loop over the Search Tools its Skills grant. It can call several tools in parallel, inspect results, refine, and finally hand off a Handoff Brief to the Summary Agent (FR-41). Every Search Tool returns citable search-result blocks. Realizes UJ-1–UJ-4.

#### FR-9: Typed Search Tools via Skills
The Support Agent has seven Search Tools, each with a strict JSON schema, granted through its Skills: ticket-lookup (`get_ticket_by_id`, `find_related_records`), incident-triage (`search_incidents`, `search_problems`), change-correlation (`search_change_requests`), sop-lookup (`search_sops`), knowledge-search (`search_knowledge_base`). The handoff Skill grants `handoff_to_summary_agent`.

Ivanti-aware parameters (no `ci` parameter on any tool):
- `search_incidents(query, statuses ∈ INCIDENT_STATUSES, priorities, updated_within_days)`
- `search_problems(query, known_errors_only → known_error = true, updated_within_days)`
- `search_change_requests(query, statuses ∈ CHANGE_STATUSES, updated_within_days)`
- `get_ticket_by_id` and `find_related_records` accept any ticket reference form (FR-5).

**Consequences:** Invalid tool input is returned to the agent as a tool error, not executed.

#### FR-10: Exact-ID path
When an Ask contains ticket references, the system retrieves those records by exact match first — on `record_id`, or on `record_number` within ITSM record types for bare numbers — and pins them into Evidence. Realizes UJ-2.

**Consequences:** An existing ID always appears in Evidence; a non-existent ID produces an explicit "record not found" statement, never a fabricated summary.

#### FR-11: Hybrid search
Search Tools combine lexical (BM25 with field boosts) and semantic (k-NN) retrieval and fuse the rankings with Reciprocal Rank Fusion, or with the OpenSearch hybrid search pipeline when configured. Query embeddings use the same model and dimensions as the Index Contract.

**Consequences:** A query worded differently from the record ("login failure" vs "SSO 401") still retrieves it in the evaluation set (SM-2).

#### FR-12: Metadata filtering
Search Tools filter by source system, record type, status (Ivanti status vocabulary), priority, known-error flag, and date range. Service/application names are matched through the query text against boosted lexical fields (`record_id`^6, `title`^3, `service`^2.5, `category`^2, `summary`^2, `breadcrumb`^2, `body`); there is no CI filter.

#### FR-13: Document-level security — *removed – no ACL/CI in v1*
There are no access groups for now; all indexed content is visible to every Support Engineer. Future: add an ACL field to the Index Contract and a filter in `retrieval/search.py`.

#### FR-14: Progressive fallback
When a search returns nothing above the relevance gates, the system retries in steps: **strict** (all filters) → **relaxed** (drops status/priority/date filters) → **no filters** (drops record-type/source restrictions too), before concluding nothing was found.

**Consequences:** Diagnostics record which step produced the results.

#### FR-15: Related-record discovery
The system finds records related to a given record (any reference form) via `related_ids` in both directions — records whose `related_ids` contain the ID, and IDs in the source record's own `related_ids` — plus semantic similarity. Realizes UJ-2.

#### FR-16: Bounded loop and degraded mode
The Support Agent stops after a configured maximum number of iterations and proceeds with Evidence gathered so far. If the Support Agent's LLM is unavailable, the Orchestrator falls back to a direct hybrid search for the Ask.

### 4.4 Evidence Preparation

#### FR-17: Relevance gates and reranking
An optional reranker reorders candidates. Chunks are dropped below the configured gates (defaults: rerank score 0.2, vector score 0.7, hybrid score 0.3).

#### FR-18: Deduplication and diversity
Chunks are deduplicated, capped per parent document, and diversified across record types according to the Ask's intent.

#### FR-19: Context budget
Evidence is capped by a token budget, with pinned IDs kept first and highest-ranked Chunks next.

#### FR-20: Recency and staleness
SOPs whose `updated_at` is older than 365 days are flagged stale; when multiple versions of an SOP exist, the newest is preferred and the conflict is surfaced. Realizes UJ-4.

### 4.5 Cited Answer Generation

**Description:** The Summary Agent ("answer writer" Persona; Skills: grounded-summary, step-extraction, record-linking, gap-reporting; no tools) receives Evidence as search-result blocks plus the Handoff Brief inside `<support_agent_brief>`, and writes the Answer.

#### FR-21: Fixed answer shape
The Answer contains, in order and only when supported by Evidence: **Summary**, **Recommended steps** (from SOPs), **Related incidents / problems / changes**, **Sources**, **Confidence & gaps**.

#### FR-22: Citations on every factual statement
Every factual statement carries at least one Citation to an Evidence Chunk; the response exposes citations with record ID, title, URL, and cited text.

#### FR-23: Evidence-only answering
The Summary Agent must not use knowledge outside Evidence for facts about the organisation's systems, tickets, or procedures; it states gaps explicitly. The Handoff Brief guides structure and emphasis but is not Evidence and cannot be cited.

#### FR-24: Conflict surfacing
When Evidence contains contradictory statements (e.g. two SOP versions), the Answer presents both with dates and sources.

### 4.6 Grounding Verification

#### FR-25: Ticket-ID verification
Every Record ID (`INC-`, `PRB-`, `CHG-`, any reference form) mentioned in the Answer must exist in Evidence, and bare "#number" references must match a known Record Number in Evidence. (SOP titles are not checked; they are covered by citations.)

#### FR-26: Citation coverage and completeness check
The verifier computes citation coverage (share of factual sentences with ≥1 Citation; default threshold 0.8) and rejects truncated (`max_tokens`) or refused outputs. On failure the Orchestrator retries once, adding a mid-conversation system message describing the failure.

#### FR-27: Insufficient-Evidence Answer
When Evidence is empty, or verification fails twice, the system returns `status = insufficient_evidence` with a plain statement and a sources list of the closest Chunks (if any). Realizes UJ-1 edge case.

#### FR-28: Confidence label
Each Answer carries `confidence` = `high | medium | low | none`, derived from evidence count, top relevance score, coverage, and verifier outcome; `none` when no Answer content is grounded. `high` also requires the Support Agent's Handoff Brief to mark `evidence_sufficient = true`.

### 4.7 Safety Guardrails

#### FR-29: PII and secret redaction
Emails, phone numbers, AWS access keys, passwords/tokens in key=value form, and (configurable) IP addresses are redacted from the Ask before logging and from Evidence before it reaches the model.

#### FR-30: Prompt-injection screening
Retrieved content is treated as untrusted data: it is passed only inside search-result blocks, never as instructions; Chunks matching injection patterns are flagged and neutralized.

#### FR-31: Optional Bedrock Guardrails
Operators can configure an Amazon Bedrock Guardrail ID/version applied to input and output; blocked content returns `status = blocked`.

#### FR-32: Refusal handling
If the model refuses, the system falls back down a configured model chain; if all refuse, it returns `status = refused` with a neutral message.

### 4.8 Knowledge Ingestion — moved to ingestion pipeline

Ingestion is owned by a separate Ingestion Pipeline. These IDs are kept so references stay stable:

- **FR-33:** Source connectors — *moved to ingestion pipeline.*
- **FR-34:** Normalization — *moved to ingestion pipeline.*
- **FR-35:** Type-aware chunking — *moved to ingestion pipeline.*
- **FR-36:** Embedding and indexing — *moved to ingestion pipeline.*
- **FR-37:** Access-group propagation — *moved to ingestion pipeline.*

This service's only obligation here is to read the Index Contract (§7) and to embed queries with the same model and dimensions.

### 4.9 Observability & Evaluation

#### FR-38: Structured logging
Each Ask logs request_id, stage latencies, tool calls (name, result count), token usage including cache read/write, and verifier outcome — never raw PII.

#### FR-39: Offline evaluation harness
A golden set of Asks (`eval/golden_set.yaml`) with expected record IDs / SOPs is runnable on demand (`eval/run_eval.py`), reporting recall@k, MRR, citation coverage, ID-hallucination rate, and refusal correctness.

### 4.10 Persona- and Skill-Based Agents

**Description:** The two agents share the workload. The Orchestrator (code) delegates to the Support Agent, selects Evidence, delegates to the Summary Agent, runs the Grounding Verifier, and returns the response to the caller. Realizes UJ-1–UJ-4.

#### FR-40: Persona and Skill definitions
Each agent is defined by a Persona (name, title, identity, principles, Skills, instructions, output) whose system prompt contains nothing per-request. An agent's tools come only from its Skills.

**Consequences (testable):**
- Rendering the same Persona twice yields byte-identical system prompts (prompt caching works).
- The Summary Agent receives no tools; the Support Agent receives exactly the tools of its six Skills.

#### FR-41: Handoff Brief contract
The Support Agent ends its work by calling the strict tool `handoff_to_summary_agent` with a Handoff Brief: `findings[{statement, sources[]}]`, `likely_cause`, `recommended_sops[]`, `gaps[]`, `evidence_sufficient`, `clarification_question` ('' = none), `clarification_options[]` (≤ 4; see FR-8).

**Consequences (testable):**
- Findings or a `likely_cause` naming ticket IDs absent from retrieved Evidence are dropped deterministically, and a warning is returned to the agent.
- If the Support Agent ends without the handoff, its final free text is used as the brief.
- Ticket IDs named in the Ask are still pre-fetched deterministically, independent of the agent.
- The Summary Agent receives the brief inside `<support_agent_brief>`, separate from the search-result blocks.

#### FR-42: Agent Trace
Each Answer includes `trace[]` of steps `{agent, skill, action, detail, results, error}` recording which agent and Skill did what (pre-fetch, tool calls, handoff, summary, verification, fallbacks).

## 5. Cross-Cutting NFRs

- **NFR-1 Latency:** p95 end-to-end < 15 s; p50 < 8 s [ASSUMPTION].
- **NFR-2 Availability:** 99.5% monthly for the API [ASSUMPTION].
- **NFR-3 Security:** IAM role-based SigV4 auth to OpenSearch and Bedrock; no long-lived secrets in code or images; TLS everywhere; least-privilege IAM; read-only access to the Knowledge Index.
- **NFR-4 Data residency:** all data and inference stay in the configured AWS region [ASSUMPTION: single region].
- **NFR-5 Cost:** prompt caching on stable system prompts and tool definitions; per-Ask token usage logged.
- **NFR-6 Testability:** core logic unit-testable without AWS using fakes.
- **NFR-7 Auditability:** every Answer reproducible from logged request_id, Evidence IDs, model ID, and prompt version.

## 6. Constraints and Guardrails

- **Safety:** read-only; no actions in source systems; no writes to the Knowledge Index.
- **Privacy:** redaction (FR-29); logs exclude raw question text by default [ASSUMPTION: configurable].
- **Cost:** default model Claude Opus 5.5; operators may choose cheaper models per agent (`ITOPS_SUPPORT_MODEL`, `ITOPS_SUMMARY_MODEL`).

## 7. Integration and Dependencies

**Out of scope / external dependency — Ingestion Pipeline.** A separate pipeline owns connectors (Ivanti, Confluence, SharePoint), chunking, embedding and indexing. This service depends on it only through the Index Contract in `infra/opensearch/index-mapping.json`:

| Field | Contract |
| --- | --- |
| `chunk_id`, `parent_id`, `chunk_index` | chunk identity and parent record/page |
| `source_system` | `ivanti | confluence | sharepoint` |
| `doc_type` | `incident | problem | change | sop` |
| `record_id`, `record_number` | canonical Record ID (`INC-10234`) or page ID; raw Ivanti number as string (keyword) |
| `title`, `body`, `summary`, `url`, `breadcrumb`, `version` | content and navigation |
| `status` | Ivanti status, lower snake_case (e.g. `waiting_for_customer`) |
| `known_error` | boolean; true for Known Error problems |
| `priority` | `"1"`..`"5"` |
| `service` | Ivanti Service (text + `.raw` keyword) |
| `category` | Ivanti Category/Subcategory (text + `.raw` keyword) |
| `owner_team` | keyword |
| `created_at`, `updated_at` | dates (UTC) |
| `related_ids` | linked record IDs |
| `embedding` | `knn_vector`, 1024 dims, `amazon.titan-embed-text-v2:0`, normalized, `cosinesimil`; embedded text = `record_id | title | breadcrumb | service | category` + body |

Not in the contract for now: `ci`, `acl_groups`, `assignment_group` (no CI or document-level security in v1).

Query-time embeddings must use the same model and dimensions. Other dependencies:

- Amazon OpenSearch Service (managed domain) or OpenSearch Serverless (vector collection).
- Amazon Bedrock (Claude models, Titan Text Embeddings V2 for queries, optional Rerank, optional Guardrails).
- Ivanti Neurons for ITSM as the system of record for incidents, problems and change requests (via the Ingestion Pipeline).
- Trusted upstream gateway that authenticates engineers and sets `X-User-Id`.

## 8. Non-Goals (Explicit)

- Not an ingestion system: no connectors, chunking, embedding of documents, or indexing.
- Not an ITSM replacement or ticket-workflow engine; Ivanti remains the system of record.
- No document-level security (access groups) or CI filtering in v1 (FR-13 removed).
- Not autonomous remediation — no command execution, no ticket writes in v1.
- Not a general-purpose chatbot; off-domain asks get a polite scope message.
- Not a monitoring/alerting system.

## 9. MVP Scope

### 9.1 In Scope
- FR-1–FR-32 and FR-38–FR-42 with API + CLI surfaces; evaluation harness; index-contract, search-pipeline and IAM samples.

### 9.2 Out of Scope for MVP
- Ingestion (FR-33–FR-37) — owned by the external Ingestion Pipeline.
- Slack/Teams/web chat UI (v2). [NOTE FOR PM] high user demand expected — revisit.
- Streaming token responses to clients (v2).
- Write actions to ITSM, multi-language content, image/attachment understanding.

## 10. Success Metrics

**Primary**
- **SM-1 Groundedness:** ITSM Record ID hallucination rate = 0 on the golden set and in sampled production. Validates FR-22, FR-25.
- **SM-2 Retrieval quality:** recall@10 ≥ 0.85 and MRR ≥ 0.6 on the golden set. Validates FR-10–FR-15.
- **SM-3 Usefulness:** ≥ 70% positive feedback after 60 days. Validates FR-21.

**Secondary**
- **SM-4 Citation coverage:** ≥ 95% of factual sentences cited in eval (gate threshold 0.8 at runtime). Validates FR-22, FR-26.
- **SM-5 Latency:** p95 < 15 s. Validates NFR-1.
- **SM-6 Correct refusal:** ≥ 90% of out-of-corpus golden Asks yield Insufficient-Evidence Answers. Validates FR-27.

**Counter-metrics (do not optimize)**
- **SM-C1 Refusal rate on in-corpus Asks** — must stay < 10%; over-strict verification would game SM-1.
- **SM-C2 Answer length** — longer answers are not better.

## 11. Open Questions

1. ~~Which ITSM product?~~ Answered: Ivanti Neurons for ITSM.
2. Which gateway sets `X-User-Id`, and how is the trust boundary enforced?
3. Managed OpenSearch domain or Serverless? Affects hybrid-pipeline availability and cost.
4. Which Bedrock regions are approved, and is Claude Opus 5.5 enabled there?
5. Retention policy for logs and feedback?
6. Who owns the golden evaluation set and how often is it refreshed?
7. How is the Index Contract versioned and changes communicated by the Ingestion Pipeline team?
8. Confirm the Ivanti status names used in our tenant match `INCIDENT_STATUSES`, `PROBLEM_STATUSES`, `CHANGE_STATUSES` in `retrieval/ivanti.py`.
9. Confirm the Ivanti relationship export the Ingestion Pipeline uses to populate `related_ids` (and that `known_error` is set reliably).
10. When will CI data and document-level security be needed? (Removed for v1.)

## 12. Assumptions Index

- §Brief — 15–30 min of search per non-trivial ticket.
- §5 NFR-1 — p95 < 15 s, p50 < 8 s.
- §5 NFR-2 — 99.5% availability.
- §5 NFR-4 — single AWS region.
- §6 — raw question text excluded from logs by default.
