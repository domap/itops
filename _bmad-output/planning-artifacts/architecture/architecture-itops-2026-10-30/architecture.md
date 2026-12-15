---
name: 'Agentic IT Ops Assistant'
type: architecture-spine
purpose: build-substrate
altitude: feature
paradigm: 'pipes-and-filters orchestration with ports-and-adapters (hexagonal) boundaries'
scope: 'Ask API/CLI and the independent SSO web UI (React SPA on S3 + CloudFront, Entra ID), query analysis, agentic retrieval over an externally built OpenSearch index, Claude-on-Bedrock summarization, grounding verification, guardrails, evaluation. Ingestion is out of scope.'
status: draft
created: '2026-10-30'
updated: '2026-11-08'
binds: [FR-1..FR-12, FR-14..FR-32, FR-38..FR-42, NFR-1..NFR-7, WEB-1..WEB-6]
sources:
  - _bmad-output/planning-artifacts/prds/prd-itops-2026-10-30/prd.md
  - _bmad-output/planning-artifacts/prds/prd-itops-2026-10-30/addendum.md
  - _bmad-output/planning-artifacts/research/technical-itops-spa-entra-sso-cloudfront-2026-11-07/research.md
companions:
  - _bmad-output/planning-artifacts/epics-and-stories.md
  - docs/project-context.md
  - docs/low-level-design.md
---

# Architecture Spine — Agentic IT Ops Assistant

Module-level detail (classes, functions, data flow per request) lives in the [Low-Level Design](../../../../docs/low-level-design.md). The ITSM source is **Ivanti Neurons for ITSM**. There is no CI filtering and no document-level security in v1.

**Web UI (added 2026-11-07):** the `ui/` React app ships as an independent web application on S3 + CloudFront, and engineers sign in with Microsoft Entra ID. The API verifies Entra access tokens itself, so the trusted `X-User-Id` gateway is retired. This replaces the 2026-11-02 UX plan for a Teams channel tab (`teams-app/`). Scope ids `WEB-1..WEB-6`: WEB-1 sign-in, WEB-2 role-gated access, WEB-3 verified identity in audit/feedback, WEB-4 independent hosting, WEB-5 long asks without timeouts, WEB-6 reproducible infrastructure.

## Design Paradigm

A **deterministic pipeline** (Orchestrator) runs filters in fixed order and delegates to two **persona- and skill-based LLM agents** that share the work: the **Support Agent** (senior L2/L3 on-call engineer) gathers and triages Evidence, and the **Summary Agent** (answer writer) writes the cited Answer. The Orchestrator returns the response to the caller. External systems sit behind **ports** (Python protocols) with AWS adapters, so the core runs under test with fakes.

```mermaid
flowchart LR
  A[Ask + gateway identity] --> G1[Input guardrails<br/>sanitize, Bedrock Guardrail]
  G1 -->|blocked| BL[status=blocked]
  G1 --> QA[Query analyzer<br/>IDs, intent, filters, time]
  QA -->|ambiguous| CQ[needs_clarification]
  QA --> IC[Intent classifier<br/>small model, JSON schema<br/>fallback: regex only]
  IC -->|out of scope, no refs,<br/>regex intent general| OOS[insufficient_evidence]
  IC -->|vague, no refs| CQ
  IC --> PF[Pre-fetch named ticket IDs]
  PF --> RA[Support Agent<br/>persona + skills, tool loop]
  RA <--> T[7 Search Tools<br/>via skills]
  T <--> HS[HybridSearcher]
  HS <--> OS[(OpenSearch<br/>index contract)]
  PF -->|Support Agent LLM down| HS
  RA -->|handoff_to_summary_agent<br/>Handoff Brief| CX[Context selection<br/>pinned IDs, diversity, caps, budget]
  CX -->|no evidence| IE[insufficient_evidence]
  CX --> SA[Summary Agent<br/>persona + skills, no tools<br/>evidence + support_agent_brief]
  SA --> GV[Grounding Verifier]
  GV -->|fail: retry once with<br/>mid-conversation system message| SA
  GV -->|fail twice| IE
  GV -->|pass| R[answered + citations]
```

| Layer | Module (`src/itops_agent/`) |
| --- | --- |
| Interfaces | `api/app.py` (`/v1/ask`, `/v1/ask/stream`, `/v1/feedback` → 202, `/healthz`), `api/auth.py` (Entra token verification → `UserContext`), `cli.py` (`itops-ask`) |
| Web UI | `ui/` — React 19 SPA (Vite, TypeScript), MSAL React sign-in, served from S3 + CloudFront |
| Infrastructure | `infra/cdk/` — AWS CDK (Python): `ApiStack`, `WebStack` |
| Wiring | `container.py` (builds adapters from settings) |
| Orchestration | `orchestrator.py` |
| Agents | `agents/llm.py` (Bedrock adapter: `AnthropicBedrockMantle`, `beta.messages` + `BetaRefusalFallbackMiddleware`, error mapping, `UsageMeter`), `agents/personas.py` (`Skill`, `Persona`, `system_prompt()`, `tools_for()`, `INTENT_CLASSIFIER_SYSTEM`), `agents/intent_classifier.py` (intent classifier, called by the Support Agent's understand step, AD-21), `agents/support_agent.py` (Support Agent: understand step, tool loop, handoff), `agents/summary_agent.py` (Summary Agent) |
| Tools | `tools/knowledge_tools.py` (7 strict tools, `EvidenceStore`, `render_search_result`) |
| Retrieval | `retrieval/ivanti.py` (Ivanti Record ID canonicalisation, reference parsing incl. `ref_spans`, status vocabulary), `retrieval/query_analyzer.py` (regex analysis, `merge_classification`, intent gate `route_intent` / `IntentRoute`), `retrieval/clients.py` (ports + OpenSearch SigV4, `BedrockEmbedder`, `BedrockReranker`), `retrieval/search.py` (`HybridSearcher`), `retrieval/context.py` (evidence selection) |
| Verification | `grounding/verifier.py` |
| Guardrails | `guardrails/sanitize.py`, `guardrails/bedrock_guardrail.py` |
| Observability | `observability/logging.py` |
| Core | `config.py`, `models.py` |

## Invariants & Rules

```mermaid
flowchart TD
  api --> container
  cli --> container
  container --> orchestrator
  orchestrator --> agents
  orchestrator --> grounding
  orchestrator --> guardrails
  orchestrator --> retrieval
  agents --> tools
  tools --> retrieval
  retrieval --> models
  grounding --> models
  agents --> models
```

### AD-1 — Evidence-only answers with native citations
- **Binds:** FR-21–FR-24
- **Prevents:** answers drawing facts from model memory; untraceable claims.
- **Rule:** Evidence reaches the Summary Agent only as Anthropic `search_result` blocks with `citations.enabled=true`, rendered by `render_search_result`; `source` = `chunk_id`. The Answer is text with citations — never via `output_config.format`.

### AD-2 — Deterministic verification gate
- **Binds:** FR-25–FR-28, SM-1
- **Prevents:** shipping hallucinated ticket IDs, uncited, truncated or refused answers.
- **Rule:** No Answer leaves the Orchestrator without passing `grounding/verifier.py`: citation coverage ≥ threshold (default 0.8), every Record ID (`INC-`/`PRB-`/`CHG-`, any reference form) present in Evidence, every bare `#number` matching a known Record Number, and no truncation/refusal. On failure, retry once with a mid-conversation system message; on second failure, return `insufficient_evidence` with a sources list. SOP titles are not checked.

### AD-3 — Retrieved content is untrusted data
- **Binds:** FR-29, FR-30
- **Prevents:** prompt injection via tickets/wiki pages; PII leakage to model or logs.
- **Rule:** Retrieved text passes `guardrails/sanitize.py` before entering any prompt and appears only inside `search_result`/`tool_result` content.

### AD-4 — Access filter in the searcher — *retired (no ACL/CI in v1)*
- **Binds:** FR-13 (removed)
- **Prevents:** identity taken from unverified headers; access filters scattered across tools when ACLs arrive.
- **Rule:** No document-level security or CI filter for now. `UserContext` holds `user_id` (the verified Entra `oid`) and `roles`, built only by `api/auth.py` (AD-13) and used for audit, feedback and the role gate. `X-User-Id` is no longer read. If ACL or CI is needed later, add it as an index field plus a filter applied centrally in `retrieval/search.py` — never in individual tools.

### AD-5 — Orchestrator is code, agents are bounded
- **Binds:** FR-16, NFR-1, NFR-5
- **Prevents:** unbounded loops, unpredictable latency/cost.
- **Rule:** Control flow lives in `orchestrator.py`: analyze the query (regex) → regex clarification? (answered by the Orchestrator; the Support Agent is never invoked; skipped on a `clarification_reply`) → delegate to the Support Agent (understand (AD-21) → early outcome `out_of_scope` / `needs_clarification` in the handoff, answered by the Orchestrator | tool loop) → select Evidence (with the handoff's merged analysis) → handoff carries a `clarification_question`? (answered `needs_clarification` by the Orchestrator with the candidate Evidence as sources — or `insufficient_evidence` "not found" when the Ask is a `clarification_reply`; the Summary Agent is never invoked) → delegate to the Summary Agent → verify (one retry) → respond to the caller. The Orchestrator itself does only deterministic work. The Support Agent loop has a max-iterations limit; the Summary Agent runs once plus at most one retry. If the Support Agent's LLM is unavailable, the Orchestrator runs direct hybrid search instead, with the regex analysis only. Every step is appended to `AgentAnswer.trace` as `AgentStep{agent, skill, action, detail, results, error}`.

### AD-6 — Claude via Bedrock through one adapter
- **Binds:** all LLM calls, FR-32
- **Prevents:** scattered client config, inconsistent model IDs, missing fallback/caching.
- **Rule:** Only `agents/llm.py` constructs `AnthropicBedrockMantle(aws_region=…)` with `BetaRefusalFallbackMiddleware`, calls `client.beta.messages`, maps SDK errors, and records usage in `UsageMeter`. Model IDs are `anthropic.`-prefixed from config. Adaptive thinking + `output_config.effort`; `tool_choice` auto with `strict: true` tools. Never send `temperature`/`top_p`/`budget_tokens`/forced `tool_choice`. Exception (AD-21): the intent classifier's client is built by `container.build_intent_llm` through the same adapter but without the refusal-fallback middleware, with a short timeout and one retry; the Orchestrator passes it to the Support Agent, which owns the classifier.

### AD-7 — Hybrid retrieval with gates and progressive fallback
- **Binds:** FR-11, FR-14, FR-17
- **Prevents:** lexical-only or vector-only blind spots; low-relevance evidence.
- **Rule:** `HybridSearcher` runs BM25 + k-NN fused by RRF (or the OpenSearch hybrid pipeline in pipeline mode), optional rerank, then gates (`min_rerank_score` 0.2, `min_vector_score` 0.7, `min_hybrid_score` 0.3), dedupe and stale flag. Lexical boosts: `record_id`^6, `title`^3, `service`^2.5, `category`^2, `summary`^2, `breadcrumb`^2, `body`. Fallback order: strict → relaxed → no filters. Exact-ID matches rank first.

### AD-8 — Read-only consumer of the index contract
- **Binds:** FR-11, FR-12, Index Contract
- **Prevents:** schema drift and embedding mismatch with the external Ingestion Pipeline.
- **Rule:** This service never writes to the index. It reads fields defined in `infra/opensearch/index-mapping.json` and embeds queries with `amazon.titan-embed-text-v2:0`, 1024 dims, normalized (`cosinesimil`); the pipeline embeds `record_id | title | breadcrumb | service | category` + body. Contract fields: `source_system` (`ivanti|confluence|sharepoint`), `record_id`, `record_number`, `service`, `category`, `owner_team`, `known_error` (boolean), `related_ids`, etc.; no `ci`, `acl_groups` or `assignment_group`. `tests/test_index_contract.py` guards model/mapping parity. Contract changes are coordinated with the Ingestion Pipeline team.

### AD-9 — Ports for every external dependency
- **Binds:** NFR-6
- **Prevents:** tests that need AWS.
- **Rule:** OpenSearch, embeddings, reranker, guardrail and LLM are accessed through protocols (`retrieval/clients.py`, `agents/llm.py`); tests use `tests/fakes.py`.

### AD-10 — Persona- and skill-based agents with a strict handoff contract
- **Binds:** FR-9, FR-23, FR-28, FR-40, FR-41, FR-42
- **Prevents:** agents with ad-hoc prompts or tool lists; per-request text breaking prompt caching; the brief smuggling in uncited or invented facts.
- **Rule:** Each agent is a `Persona(name, title, identity, principles, skills, instructions, output)` from `agents/personas.py`. `system_prompt()` renders only the Persona and its Skills — nothing per-request. An agent's tools come only from `tools_for(persona)`; the Summary Agent has none.
  - Support Agent Skills: ticket-lookup (`get_ticket_by_id`, `find_related_records`), incident-triage (`search_incidents`, `search_problems`), change-correlation (`search_change_requests`), sop-lookup (`search_sops`), knowledge-search (`search_knowledge_base`), handoff (`handoff_to_summary_agent`).
  - Summary Agent Skills: grounded-summary, step-extraction, record-linking, gap-reporting.
  - Handoff Brief (strict tool input): `findings[{statement, sources[]}]`, `likely_cause`, `recommended_sops[]`, `gaps[]`, `evidence_sufficient`. Findings or `likely_cause` naming ticket IDs not in retrieved Evidence are dropped in code, with a warning returned. Without a handoff, the agent's final free text becomes the brief.
  - The brief reaches the Summary Agent inside `<support_agent_brief>`, separate from the search-result blocks; it guides but is never a citable source.
  - Named ticket IDs are pre-fetched in code before the Support Agent runs.
  - The intent classifier is not a Support Agent tool or Skill: the Support Agent calls it in code in its understand step (AD-21), before its tool loop; the persona and its system prompt are unchanged.
  - `confidence = high` requires `evidence_sufficient = true`.

### AD-11 — Ivanti conventions in one module
- **Binds:** FR-5, FR-9, FR-10, FR-15, FR-25
- **Prevents:** inconsistent ticket-ID formats and status names across analyzer, tools, searcher and verifier.
- **Rule:** All Ivanti knowledge lives in `retrieval/ivanti.py`: canonical Record IDs `INC-<n>` / `PRB-<n>` / `CHG-<n>` (no leading zeros; raw `record_number` as string), parsing of free-text references ("incident 10234", "inc10234", "Problem #512", "CR/RFC/change request 3301" → CHG, bare "#10234"/"ticket 10234" → type-unknown number; written-out words need a marker or 4+ digits, short prefixes need 3+ digits), and the status vocabulary (`INCIDENT_STATUSES`, `PROBLEM_STATUSES`, `CHANGE_STATUSES`, `STATUS_WORDS`). `QueryAnalysis` carries `record_ids` and `record_numbers`; `get_records` matches `record_id` OR `record_number` within ITSM types; `find_related` matches `related_ids` in both directions.

### AD-12 — Browser sign-in: MSAL React, redirect only
- **Binds:** WEB-1
- **Prevents:** mixed popup/redirect flows; tokens fetched in many places; a broken bridge page; redirect loops; per-environment builds.
- **Rule:**
  - **Libraries and setup:**
    - `@azure/msal-react` 5.x, `@azure/msal-browser` 5.x, `react` ^19.2.1.
    - One `PublicClientApplication` in `ui/src/auth/`, awaited with `initialize()` before render.
    - Authority `https://login.microsoftonline.com/{tenantId}`.
  - **Sign-in:**
    - `loginRedirect` only; never popups.
    - `redirectUri` and `postLogoutRedirectUri` = `<origin>/redirect.html`, a second Vite entry that calls `broadcastResponseToMainFrame()` and never loads `MsalProvider`.
    - Cache: `sessionStorage`.
  - **Tokens:**
    - Only `ui/src/api.ts` attaches tokens: `acquireTokenSilent({scopes:[apiScope]})` before every call.
    - Silent failure → `acquireTokenRedirect`. Silent failure means `InteractionRequiredAuthError`, or a `BrowserAuthError` with code `timed_out` or `monitor_window_timeout`.
    - **API 401:** retry once with `forceRefresh: true`. If that also fails, redirect at most once per tab session (a flag in sessionStorage); after that, show the "Sign-in failed" screen.
    - **API 403 or Entra `AADSTS50105`:** show the "No access" screen naming the ITOps Users group. Never redirect.
  - **Sign-out:** `logoutRedirect`, after clearing the app's own sessionStorage keys (question history included, see AD-18).
  - **Runtime config:**
    - Read from `/config.json` with exactly these keys: `tenantId`, `spaClientId`, `apiScope` (full form `api://<apiAppId>/access_as_user`) and `sourceHosts` (string[]).
    - The API base is always the relative `/api`; it is not configurable.
    - Fetched before MSAL is created. If it fails, show a "Configuration missing" screen.
    - `config.json` never ships in the build (`ui/public/` must not contain it). In dev, Vite serves `ui/config.dev.json` at `/config.json`.

### AD-13 — The API verifies Entra access tokens
- **Binds:** WEB-2, WEB-3, NFR-3
- **Prevents:** spoofed identity; tokens issued for other resources or clients; scope and audience strings drifting between UI, API and infrastructure; a dev-only switch reaching AWS.
- **Rule:**
  - **Library:** `api/auth.py` is the only reader of `Authorization`. It uses PyJWT ≥2.14 with one `PyJWKClient` on `https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys`. The fetch runs in the threadpool and keeps PyJWT's unknown-`kid` cooldown.
  - **Required claims:**
    - alg `RS256` only; `ver` = `2.0`
    - `aud` = `ITOPS_AUTH_AUDIENCE` (the API client-ID **GUID**, never the `api://` form)
    - `iss` = `https://login.microsoftonline.com/{tenant}/v2.0`; `tid` = `ITOPS_AUTH_TENANT_ID`
    - `azp` ∈ `ITOPS_AUTH_ALLOWED_CLIENTS` (default: the SPA client ID)
    - `oid` present; `exp`/`nbf` valid with 60 s leeway
    - `ITOPS_AUTH_SCOPE` (short name `access_as_user`) is an exact element of `scp.split()`
    - `ITOPS_AUTH_ROLE` (`ITOps.User`) is an exact element of `roles`
  - **Result:** `UserContext(user_id=oid, roles)`.
  - **Errors:** missing or invalid token → 401 `unauthenticated` with `WWW-Authenticate: Bearer`. Valid token but missing scope, role or client → 403 `forbidden`.
  - **Coverage:** every `/v1/*` route requires it. `/healthz` stays open and returns `{"status":"ok"}` only (no version outside `local`).
  - **Request ids:** the server always generates `request_id`, ignores any client `X-Request-Id`, and returns it in the `X-Request-Id` response header.
  - **Environment guard:**
    - `ITOPS_ENV` is `local`, `dev` or `prod`. `ITOPS_AUTH_MODE` is `entra` (default) or `disabled`.
    - `disabled` is accepted only when `ITOPS_ENV=local`; any other combination fails startup. In `local`, the server binds 127.0.0.1.
    - `/docs` and `/openapi.json` are served only in `local`.
    - A CDK assertion fails synth if a task definition sets `ITOPS_AUTH_MODE=disabled` or `ITOPS_ENV=local`.
  - **Entra layout** (runbook `docs/runbooks/entra-app-registration.md`):
    - A SPA registration (redirect URI `<origin>/redirect.html`) and an API registration exposing `api://<apiAppId>/access_as_user`, with `requestedAccessTokenVersion: 2` and the SPA pre-authorized.
    - App role `ITOps.User` is defined **on the API registration** and assigned to security groups in the **API's enterprise app**, which has "Assignment required" **on**. `ITOps.Admin` is reserved.
  - **One source for IDs:** tenant ID, SPA client ID and API app ID come from one per-environment CDK context record (`infra/cdk/cdk.json` → `env.<name>`). ApiStack derives the `ITOPS_AUTH_*` values from it, and WebStack derives `config.json` from it.

### AD-14 — Edge: private S3 + one CloudFront distribution
- **Binds:** WEB-4
- **Prevents:** a public bucket; deep-link handling that masks API errors; stale `index.html`; uploads that delete each other's files; CSP drift that breaks sign-in or silent renewal.
- **Rule:**
  - **Bucket:** private, Block Public Access on, bucket owner enforced, versioning on (noncurrent versions expire after 30 days). CloudFront reads it only through OAC (`S3BucketOrigin.with_origin_access_control`).
  - **Uploads (WebStack is the only writer):** three `BucketDeployment`s with `prune=false`:
    1. `assets/*`: `public, max-age=31536000, immutable`
    2. `index.html` and `redirect.html`: `no-cache` and `no-store`
    3. `config.json`, from the AD-13 context record via `Source.json_data`: `no-cache`
    - Old hashed assets stay, so open tabs keep working.
  - **Deep links:** a viewer-request CloudFront Function `spa-rewrite` on the default behavior maps paths with no file extension to `/index.html`. No custom error responses.
  - **Response headers policy `itops-web`** (default behavior): HSTS 1 year, nosniff, `Referrer-Policy: strict-origin-when-cross-origin`, and this CSP:
    `default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self' https://login.microsoftonline.com; frame-src 'self' https://login.microsoftonline.com; frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'`
    - `'unsafe-inline'` covers React `style` attributes only.
  - **Behavior `/redirect.html`, policy `itops-bridge`:** the same headers but `frame-ancestors 'self'` (silent renewal loads the bridge in a hidden iframe), and never COOP.
  - **Behavior `/api/*`:** `itops-web` minus the CSP. The API also sets `Cache-Control: no-store` itself.

### AD-15 — `/api/*` through the same distribution to an internal ALB
- **Binds:** WEB-4, NFR-3
- **Prevents:** CORS; calls that skip CloudFront; dev/AWS path differences; a cross-stack ordering deadlock; intermittent 502s.
- **Rule:**
  - **Path:** the UI calls the relative path `/api/v1/...`. A viewer-request CloudFront Function `strip-api` on `/api/*` removes the prefix; the Vite dev proxy does the same.
  - **Behavior:** CachingDisabled (which also disables compression), all methods, origin request policy AllViewerExceptHostHeader (forwards `Authorization`).
  - **Origin:** a CloudFront **VPC origin** to an **internal** ALB in private subnets. Origin response timeout 60 s, ALB idle timeout 120 s, uvicorn `timeout_keep_alive` 125 s.
  - **Ownership and order:**
    - **ApiStack** owns the ALB, its security group (ingress only from the CloudFront origin-facing managed prefix list on the listener port) and the task security group (ingress only from the ALB SG on 8080).
    - **WebStack** owns the VPC origin.
    - ApiStack deploys first; WebStack imports the ALB by ARN.
    - Tightening the ALB rule to the VPC-origins service security group is Deferred.
  - **Protocol:**
    - `prod`: HTTPS only, TLS 1.2+, to an HTTPS:443 listener with an ACM certificate for `itops-api-origin.<corp-domain>`. The VPC origin's domain is that name, and the ALB has no HTTP listener.
    - `dev`: may use HTTP:80 with an `http-only` origin until that domain exists.
  - **VPC prerequisites** (checked before the first deploy):
    - Internet gateway attached; supported Region and AZs (not `use1-az3`).
    - Private subnets with NAT egress for Entra JWKS.
    - A path to Bedrock, ECR, CloudWatch Logs and OpenSearch, through NAT or VPC endpoints.
  - **No CORS:** the API sends no CORS headers.

### AD-16 — Long asks stream NDJSON
- **Binds:** WEB-5, NFR-1
- **Prevents:** asks cut off by CloudFront; UI and API disagreeing on events or endings; steps missing from the stream; Bedrock spend after the user leaves.
- **Rule:**
  - **Endpoint:** `POST /v1/ask/stream` (same body as `/v1/ask`). Auth runs **before** the response starts, so 401/403 are ordinary JSON responses. A `200` is `application/x-ndjson`, one JSON object per line:
    - `{"type":"step","step":AgentStep}` for each trace step
    - `{"type":"heartbeat"}` at least every 10 s
    - exactly one final line: `{"type":"answer","answer":AgentAnswer}` for **every** Orchestrator outcome (answered, blocked, refused, insufficient_evidence, needs_clarification), or `{"type":"error","error":{"code","message","request_id"}}` only when no `AgentAnswer` exists (unhandled exception, `deadline_exceeded`)
    - If the stream ends without a final line, the UI shows "Connection lost" and keeps the steps already received.
  - **Trace recording:**
    - One `TraceRecorder` owns the trace. The Orchestrator, Support Agent and Summary Agent add steps only through `recorder.add(step)`; nothing appends to the list directly.
    - The recorder calls an optional `on_step(step)` synchronously in the worker thread. The endpoint hands each step to the event loop through `loop.call_soon_threadsafe` into a bounded `asyncio.Queue`.
  - **Stopping:**
    - On client disconnect, the endpoint sets a cancel flag. The Orchestrator checks it between steps and the Support Agent checks it before each loop iteration, and no further LLM calls are made.
    - Server deadline `ITOPS_ASK_DEADLINE_S` (default 240): when it passes, the stream ends with error `deadline_exceeded`.
  - **Client:** the UI reads the stream with `fetch` and a reader, never `EventSource`.
  - **`POST /v1/ask`** (plain JSON, same auth) stays for non-streaming clients and tests. The CLI calls the Orchestrator in-process.
  - **Gate:** a spike proves, in `dev`, that NDJSON arrives unbuffered through CloudFront, the VPC origin and the ALB, and that `Authorization` reaches the API on POST **and** GET. If it fails, switch to `POST /v1/ask/jobs` → 202 + `GET /v1/ask/jobs/{id}`, backed by DynamoDB, and amend this AD.

### AD-17 — Infrastructure in AWS CDK (Python)
- **Binds:** WEB-6
- **Prevents:** console-built drift; two IaC tools owning one resource; two owners of shared IDs.
- **Rule:**
  - All AWS resources for the UI and API live in `infra/cdk/` (aws-cdk-lib v2, pinned): `ApiStack` (ECS Fargate service, internal ALB, task role from `infra/iam/policy.json`) and `WebStack` (bucket, distribution, functions, policies, VPC origin, uploads).
  - The existing VPC is imported with `Vpc.from_lookup` (prerequisites in AD-15); this project never creates a VPC.
  - One stack pair per environment (`dev`, `prod`), named `itops-<stack>-<env>`. Per-environment values live only in the `cdk.json` context record (AD-13).
  - Entra registrations and OpenSearch stay outside CDK.

### AD-18 — Untrusted answer content is rendered through one locked-down path
- **Binds:** WEB-1, AD-3
- **Prevents:** injected markdown in tickets or wiki pages producing overlays, phishing links or data-leaking links in the UI; answers left behind on shared browsers.
- **Rule:**
  - **One renderer:** `answer_markdown` is rendered only by `ui/src/format.ts`, through marked + DOMPurify with a fixed allow-list: `p, br, ul, ol, li, strong, em, code, pre, blockquote, h3–h6, table, thead, tbody, tr, th, td, a`. No `style`, `img`, `form` or `iframe`.
  - **Links:** only `https:` and `mailto:` URIs; links open with `rel="noopener noreferrer"`. Citation chips are added after sanitising. No other component uses `dangerouslySetInnerHTML`.
  - **Source links:** a source card links `doc.url` only when its protocol is `https:` and its host is in `config.sourceHosts`; otherwise the URL shows as plain text.
  - **Test:** a unit test feeds a payload corpus (script, `javascript:` links, style overlays, forms, img beacons) and asserts none survive.
  - **History:** question history lives in `sessionStorage` under a key that includes the user's `oid`, and is cleared on sign-out. No answer content goes to `localStorage`.
  - **Feedback:** comments pass `guardrails/sanitize.redact` before they are logged.

### AD-19 — Per-user limits
- **Binds:** NFR-1, NFR-5
- **Prevents:** one user or script exhausting Bedrock quota or budget.
- **Rule:**
  - An in-memory limiter in `api/` keyed by `oid`, per task: at most 2 concurrent asks and 20 asks per 10 minutes. Over the limit → 429 `rate_limited` with `Retry-After`.
  - Limits are configurable (`ITOPS_LIMIT_CONCURRENT`, `ITOPS_LIMIT_PER_10M`). Being per task, they are approximate by design; a shared store is Deferred.
  - The AD-16 deadline applies to both ask endpoints.

### AD-20 — Operations baseline
- **Binds:** NFR-1, NFR-4, WEB-6
- **Prevents:** a broken deploy with no way back; silent outages; each stack inventing its own sizing and alarms.
- **Rule:**
  - **Image and sizing:** `ContainerImage.from_asset` from the repo `Dockerfile`, built for linux/arm64. Fargate 1 vCPU / 2 GB, 2 tasks minimum, auto-scaling 2–6 on 60% CPU.
  - **Rollback:**
    - API: ECS deployment circuit breaker with rollback on.
    - UI: S3 versioning plus kept assets (AD-14) for rollback; to roll back, redeploy the previous build.
  - **Logs and alarms:** log retention 90 days. Alarms go to an SNS topic `itops-alerts-<env>`:
    - ALB target 5xx > 5 in 5 minutes
    - unhealthy targets ≥ 1 for 5 minutes
    - CloudFront 5xx rate > 5%
    - p95 ask latency > 180 s (from the structlog `answer` event via a metric filter)
  - **Secrets:** none in configuration; AWS access comes from the task role. Non-secret settings are task environment variables derived from the context record.

### AD-21 — Intent classification: deterministic gate first, owned by the Support Agent
- **Binds:** FR-5–FR-8, FR-16
- **Prevents:** wrong single-intent regex guesses steering the Support Agent's hints and evidence diversity (the direct-search fallback after a Support Agent outage deliberately uses the regex analysis only); a classifier outage or refusal failing or escalating the request; structured output leaking into the Answer; paying an LLM call for literal questions the regex already understands.
- **Rule:**
  - Ownership: the Support Agent's first step, `understand`, runs the gate and the classifier before its Opus tool loop. A merged analysis that is out of scope or needs clarification returns early in `SupportHandoff` (`stopped_reason` `out_of_scope` / `needs_clarification`, `iterations=0`, no Opus call); the Orchestrator answers it. `SupportHandoff.analysis` always carries the analysis the agent worked from. Trace steps `route_intent` and `classify_intent` are recorded under agent `Support Agent`, skill `query-understanding`.
  - Deterministic gate (`retrieval/query_analyzer.route_intent`): a question is literal (rules route, no LLM call) when it has exactly one `INTENT_PATTERNS` match, no cue word (after, since, again, keep(s), recur*, why, patch*, upgrad*, releas*, maintenance, changed, caused) and no time phrase the regex leaves unparsed; or when it is only ticket refs plus lookup words. A literal question must also name a subject: a ticket ref, or a word left after dropping the intent-pattern words and generic words (it, app, system, server, website, issue, error, not working, …). Vague questions such as "app is down" or "it's not working" therefore go to the classifier, which can ask the engineer for the missing specifics (service, exact error, when it started, ticket number); the UI's "Add details to my question" lets them ask again. Everything else goes to the classifier. Reasons (in precedence order): `refs-lookup`, `cue:<word>`, `time:<phrase>`, `no-subject`, `no-pattern`, `multi-pattern`, `single-pattern:<intent>`. On the rules route the Support Agent request is byte-identical to the kill-switch-off request.
  - Accepted trade-off: vague single-pattern questions ("app is down") now pay one small-model call and may get a clarifying question instead of a best-effort search. `GENERIC_WORDS` in `query_analyzer.py` is a maintained list; extend it when the trace shows vague questions taking the rules route.
  - Accepted trade-off: literal-looking off-topic questions (single pattern, no cue, e.g. "how do I bake sourdough bread") take the rules route, so they skip out-of-scope detection and run the normal search.
  - On the llm route, `agents/intent_classifier.py` makes one call to `ITOPS_INTENT_MODEL` (default `anthropic.claude-haiku-5-5`) through `LLM.create` (AD-6) with `output_config.format` json_schema and `ITOPS_INTENT_EFFORT` (default `low`). No tools, no forced `tool_choice`, no sampling params. The system prompt `INTENT_CLASSIFIER_SYSTEM` is a frozen constant in `agents/personas.py`. Only the redacted question is sent — never ticket bodies or Evidence.
  - `output_config.format` is allowed for this classification only, never for the Answer (AD-1).
  - Output (`IntentClassification`): primary/secondary intents (existing `Intent` values only), service, symptom, a time-window bucket, `in_scope`, clarification, suggested Support Agent skills. `retrieval/query_analyzer.merge_classification` merges it into `QueryAnalysis`; record ids/numbers, priorities, statuses, acronym expansions and an explicit regex time window always come from regex.
  - Any failure (LLMError, refusal, max_tokens, invalid JSON or enum) falls back to regex-only analysis (`intent_source="rules"`, trace `classify_intent` `fallback=rules`). The classifier's client has no refusal-fallback middleware, so refusals never escalate.
  - Out of scope short-circuits only when `in_scope=false` AND no ticket refs AND the regex intent is `general`; otherwise it is a hint. Model clarification questions pass the OUTPUT guardrail before they are shown.
  - Clarification after searching (2026-11-09): the Support Agent decides, after its tool loop, whether it can answer without guessing. If not, its handoff carries `clarification_question` (naming the candidates or the missing detail) and up to 4 `clarification_options`; the Orchestrator returns `needs_clarification` (confidence `none`, `sources` = selected Evidence) without a Summary Agent call. Question and options pass the OUTPUT guardrail together (fallback `DEFAULT_CLARIFICATION`, no options); a question naming an unretrieved record id is replaced the same way, and options naming one are dropped (handoff unknown-id rule). Trace `needs_clarification` `source=support_agent`. The pre-search gate and classifier are unchanged; the generic no-match clarification remains a backstop. No server-side conversation state: the engineer's reply is a new ask with `clarification_reply: true` (the only reply state). One round only: a reply skips the pre-search clarification (regex and classifier) and is never answered `needs_clarification`; an agent question or the no-match backstop on a reply becomes `insufficient_evidence` (`NOT_FOUND_AFTER_REPLY`, sources kept, trace `not_found_after_reply`). Candidates named in the question/options are pinned in Evidence selection; a question over 400 characters is replaced by `DEFAULT_CLARIFICATION`.
  - The result guides the Support Agent but never restricts its tools. `ITOPS_INTENT_CLASSIFIER_ENABLED=false` restores regex-only behaviour exactly.
  - Consistent routing across ticket types (amended 2026-12-15): record-type words (`CR`, `CRs`, `CHG`, `RFC`, `change request`, `incident`, `INC`, `PRB`, `problem record`, `problem` before a number) are a record-type hint, never an intent: they leave `INTENT_PATTERNS` and fill `QueryAnalysis.record_types`, which fills an unrestricted `doc_types` filter and extends a restricted one (regex and merged analysis alike). Any question with a ticket ref and no cue word or unparsed time phrase takes the rules route (reason `refs`, after `refs-lookup`, `cue:*`, `time:*`), whatever the ticket type and extra words; the named records are pre-fetched. A question that is only a 5–9 digit number plus lookup words ("1710304", "summarise 1710304") is a ticket number; a number inside a sentence is not (`extract_refs` is unchanged for tool arguments). The AD-21 shortcut stays (user decision): a question without a ticket ref that matches exactly one regex pattern and names a subject keeps the rules route; record-type words no longer count as a subject. New reason order: `refs-lookup`, `cue:<word>`, `time:<phrase>`, `refs`, `no-subject`, `no-pattern`, `multi-pattern`, `single-pattern:<intent>`.
  - Search before asking (2026-12-15): a Support Agent handoff with a `clarification_question` before any work tool ran and with no pre-fetched record is rejected once (`tool_result` `is_error`, "search first"; trace `rejected: clarification before any search`; log `clarification_rejected`) and the loop continues; a second early ask is accepted. Named tickets a successful lookup reported missing (`get_ticket_by_id`'s "Not found in the index" note; a failed lookup proves nothing) are reported plainly: the response starts "`CHG-71862 isn't in the knowledge base.`" (`Ticket <n>` for a bare number; trace `refs_not_found`). Every `needs_clarification` stop logs a `clarification` line with `source` (`regex`, `llm`, `support_agent`, `no_match`) and `reason` (a classifier stop also logs `clarification_route` with the gate reason); a replaced agent question logs `clarification_replaced` with `reason` `unknown_ids` (plus the ids) or `too_long`. Spec: `_bmad-output/implementation-artifacts/spec-consistent-query-routing.md`.

## Consistency Conventions

| Concern | Convention |
| --- | --- |
| Naming | snake_case modules/functions; PascalCase Pydantic models; tool names snake_case verbs (`search_incidents`) |
| IDs | Ivanti Record IDs `INC-10234` / `PRB-512` / `CHG-3301` (no leading zeros); `record_number` string; `chunk_id` from the index; `request_id` UUID4 |
| Index values | `source_system` `ivanti|confluence|sharepoint`; `priority` `"1"`..`"5"`; `status` Ivanti lower snake_case (e.g. `waiting_for_customer`); Known Error = `known_error: true` |
| Dates | ISO-8601 UTC, timezone-aware `datetime` |
| Answer | `status`: answered, needs_clarification, insufficient_evidence, refused, blocked, error; `confidence`: high, medium, low, none |
| Errors | API errors as `{"error": {"code", "message", "request_id"}}`; every non-2xx from `/v1/*` (auth and validation included) uses this envelope via FastAPI exception handlers; codes `unauthenticated` 401, `forbidden` 403, `rate_limited` 429, `deadline_exceeded`; the UI treats a non-JSON error body (CloudFront HTML/XML) as `upstream_unavailable`; tool errors as `tool_result` with `is_error: true` |
| Identity | user key = Entra `oid`; logs carry `user_id` (oid) only — never `preferred_username`, `name` or tokens |
| UI | TypeScript strict; components PascalCase in `ui/src/components/`; auth code only in `ui/src/auth/`; network code only in `ui/src/api.ts`; types mirror `models.py` in `ui/src/types.ts` |
| Config | `pydantic-settings`, env prefix `ITOPS_`; no secrets in code; AWS creds from role chain |
| Logging | structlog JSON via `observability/logging.py`; always `request_id`, `stage`, `latency_ms`; never raw PII |
| Agents & prompts | Personas and Skills in `agents/personas.py`; system prompts frozen (nothing per-request) for caching; skill names kebab-case (`incident-triage`) |
| Config | models/effort per agent: `ITOPS_SUPPORT_MODEL`, `ITOPS_SUMMARY_MODEL`, `ITOPS_SUPPORT_EFFORT` (default medium), `ITOPS_SUMMARY_EFFORT` (default high), `ITOPS_INTENT_MODEL` (default `anthropic.claude-haiku-5-5`), `ITOPS_INTENT_EFFORT` (default low) |

## Stack

| Name | Version |
| --- | --- |
| Python | 3.12 |
| uv | ≥0.12 |
| anthropic[bedrock] | ≥2.3.0 |
| opensearch-py | ≥3.2.0 |
| boto3 | ≥1.43 |
| FastAPI / uvicorn | ≥0.162 / ≥0.54 |
| pydantic / pydantic-settings | ≥2.14 / ≥2.16 |
| structlog | ≥26.1 |
| Claude models (Bedrock) | `anthropic.claude-opus-5-5` (default), `anthropic.claude-sonnet-5-5`, `anthropic.claude-haiku-5-5` |
| Query embeddings | `amazon.titan-embed-text-v2:0` (1024-d, normalized) |
| Reranker (optional) | `amazon.rerank-v1:0` / `cohere.rerank-v3-5:0` |
| OpenSearch | Amazon OpenSearch Service 2.x domain or Serverless vector collection |
| PyJWT | ≥2.14 (2.15.1 current) |
| React / Vite / TypeScript | ^19.2.1 / 8.x / 7.x (as pinned in `ui/package.json`), strict |
| @azure/msal-browser / @azure/msal-react | ^5.29 / ^5.8 |
| aws-cdk-lib (Python) | 2.x pinned (2.275.0 current) |

## Structural Seed

```mermaid
flowchart LR
  subgraph External[Out of scope]
    IV[Ivanti Neurons for ITSM]
    PIPE[Ingestion Pipeline<br/>connectors, chunking,<br/>embedding, indexing]
  end
  IV --> PIPE
  ENG[Support Engineer<br/>browser] -->|1 sign-in redirect, PKCE| ENTRA[Microsoft Entra ID<br/>SPA app + API app<br/>role ITOps.User]
  ENG -->|2 HTTPS| CF
  subgraph AWS[AWS account / region]
    CF[CloudFront<br/>headers policy + CSP<br/>2 CloudFront Functions]
    S3[(S3 bucket, private<br/>OAC: index.html,<br/>redirect.html, config.json, assets)]
    subgraph VPC[Existing VPC, private subnets]
      ALB[Internal ALB<br/>idle timeout 120 s]
      API[itops-agent API<br/>ECS Fargate<br/>verifies Entra JWT]
    end
    OS[(OpenSearch<br/>index contract)]
    BR[Amazon Bedrock<br/>Claude, Titan, Rerank, Guardrails]
    CW[CloudWatch Logs]
  end
  CF -->|default behavior| S3
  CF -->|/api/* via VPC origin<br/>no cache, 60 s response timeout| ALB --> API
  API -.->|JWKS keys, cached| ENTRA
  PIPE -->|writes| OS
  API -->|read only| OS
  API --> BR
  API --> CW
```

```mermaid
sequenceDiagram
  participant B as Browser (SPA)
  participant E as Entra ID
  participant C as CloudFront
  participant A as API
  B->>E: loginRedirect (auth code + PKCE)
  E-->>B: /redirect.html (bridge) → tokens in sessionStorage
  B->>B: acquireTokenSilent(api://<api-app>/access_as_user)
  B->>C: POST /api/v1/ask/stream, Authorization: Bearer
  C->>A: POST /v1/ask/stream (prefix stripped)
  A->>A: verify sig, iss, aud, exp, tid, scp, role
  A-->>B: NDJSON: step… heartbeat… answer
```

```text
itops/
  ui/                      React SPA: index.html, redirect.html, src/auth/, src/api.ts
  infra/cdk/               CDK app: app.py, stacks/api_stack.py, stacks/web_stack.py, functions/*.js
  docs/runbooks/entra-app-registration.md
  src/itops_agent/
    api/app.py  api/auth.py  cli.py  container.py  orchestrator.py  config.py  models.py
    agents/     llm.py personas.py intent_classifier.py support_agent.py summary_agent.py
    tools/      knowledge_tools.py
    retrieval/  ivanti.py query_analyzer.py clients.py search.py context.py
    grounding/  verifier.py
    guardrails/ sanitize.py bedrock_guardrail.py
    observability/logging.py
  tests/fakes.py  tests/test_index_contract.py
  eval/golden_set.yaml  eval/run_eval.py  eval/intent_set.yaml  eval/run_intent_eval.py
  infra/opensearch/index-mapping.json  infra/opensearch/hybrid-search-pipeline.json
  infra/iam/policy.json
  docs/project-context.md  docs/low-level-design.md
```

## Capability → Architecture Map

| Capability / Area | Lives in | Governed by |
| --- | --- | --- |
| FR-1–FR-4 Ask interface | `api/app.py`, `cli.py`, `container.py` | Conventions |
| WEB-1 Sign-in | `ui/src/auth/`, `ui/redirect.html`, Entra SPA registration | AD-12 |
| WEB-2, WEB-3 Access + identity | `api/auth.py`, `models.py` (`UserContext`), Entra API registration | AD-13, AD-4 |
| WEB-4 Hosting | `infra/cdk/stacks/web_stack.py`, `infra/cdk/functions/` | AD-14, AD-15 |
| WEB-5 Long asks | `api/app.py` (`/v1/ask/stream`), `orchestrator.py` (step callback), `ui/src/api.ts` | AD-16 |
| WEB-6 Infrastructure + operations | `infra/cdk/` | AD-17, AD-20 |
| Safe rendering, limits | `ui/src/format.ts`, `api/` limiter | AD-18, AD-19 |
| FR-5–FR-8 Query understanding | `retrieval/query_analyzer.py`, `retrieval/ivanti.py`, `agents/intent_classifier.py` | AD-5, AD-11, AD-21 |
| FR-9 Search Tools | `tools/knowledge_tools.py`, granted via `agents/personas.py` | AD-1, AD-10, AD-11 |
| FR-10–FR-12, FR-14–FR-15 Search | `retrieval/search.py`, `retrieval/clients.py`, `retrieval/ivanti.py` | AD-7, AD-8, AD-11 |
| FR-13 Document-level security | removed – no ACL/CI in v1 | AD-4 (retired) |
| FR-16 Bounded loop / degraded mode | `agents/support_agent.py`, `orchestrator.py` | AD-5 |
| FR-17–FR-20 Evidence prep | `retrieval/search.py` (gates, rerank, dedupe, stale), `retrieval/context.py` (selection, budget) | AD-7 |
| FR-21–FR-24 Cited answer | `agents/summary_agent.py`, `agents/personas.py` | AD-1, AD-6, AD-10 |
| FR-40–FR-42 Personas, handoff, trace | `agents/personas.py`, `agents/support_agent.py`, `agents/summary_agent.py`, `orchestrator.py`, `models.py` (`AgentStep`) | AD-5, AD-10 |
| FR-25–FR-28 Verification | `grounding/verifier.py`, `orchestrator.py` | AD-2, AD-11 |
| FR-29–FR-31 Guardrails | `guardrails/sanitize.py`, `guardrails/bedrock_guardrail.py` | AD-3 |
| FR-32 Refusals | `agents/llm.py` | AD-6 |
| FR-33–FR-37 Ingestion | external Ingestion Pipeline | AD-8 (contract only) |
| FR-38 Logging | `observability/logging.py`, `agents/llm.py` (`UsageMeter`) | Conventions |
| FR-39 Evaluation | `eval/golden_set.yaml`, `eval/run_eval.py` | — |

## Deferred

- **Document-level security and CI filtering:** not needed for now. Add as an index field plus a filter in `retrieval/search.py` when required (AD-4 seam).
- ~~Gateway choice and trust enforcement~~: resolved by AD-13 and AD-15 (2026-11-07).
- ~~Streaming responses~~: resolved by AD-16 for the web UI. `/v1/ask` stays plain JSON.
- **WAF on CloudFront:** add a us-east-1 web ACL (IP allow-list plus managed rules, about $10–15 a month) when security review asks for it.
- **Custom domain and certificate:** `itops.<corp-domain>` with an ACM certificate in us-east-1; the name is not chosen yet. Until then, use the CloudFront default domain in `dev`.
- **Tighter ALB ingress:** restrict the ALB SG to the CloudFront VPC-origins service security group (looked up after the VPC origin exists) instead of the managed prefix list.
- **App-only (service-to-service) callers:** the API accepts user tokens only. Add an app role and `oid == sub` handling when a service needs `/v1/ask`.
- **Shared rate-limit store:** move AD-19 limits to a shared store if per-task limits prove too loose.
- **Conversation memory store:** v1 is stateless; the client passes history.
- **Feedback persistence beyond logs:** v1 logs only.
- **Index Contract versioning:** agree a process with the Ingestion Pipeline team.
- **CI/CD pipeline for `cdk deploy`:** manual deploys from a workstation role until a pipeline is chosen.
