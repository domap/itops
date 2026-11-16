# Agentic IT Ops Assistant

A retrieval service that answers support engineers' questions using **Ivanti** incidents, problems
and change requests, plus SOPs from Confluence and SharePoint. Every answer is grounded in
retrieved records and cited. Claude models on **Amazon Bedrock** do the reasoning. Search runs
on **Amazon OpenSearch**.

> Scope: this service covers **retrieval and answering only**. A separate ingestion pipeline
> loads the data into OpenSearch. The two meet at the index contract in
> [infra/opensearch/README.md](infra/opensearch/README.md).

Planning was done with **BMAD Method v6.12.4**. The planning documents are in
[_bmad-output/planning-artifacts/](_bmad-output/planning-artifacts/), and the conventions for
AI dev agents are in [docs/project-context.md](docs/project-context.md).

## Agents: personas with skills

Two Claude agents split the work, each defined as a persona with skills
([agents/personas.py](src/itops_agent/agents/personas.py)). A skill groups the tools an agent may
use, so each agent only sees the tools its skills grant. The **Orchestrator** is plain code: it
assigns work to the agents, checks the result, and replies to the caller.

| Agent | Persona | Skills | Output |
|---|---|---|---|
| **Support Agent** | Senior L2/L3 on-call engineer | `ticket-lookup` · `incident-triage` · `change-correlation` · `sop-lookup` · `knowledge-search` · `handoff` | Evidence plus a triage brief (findings with sources, likely cause, SOPs, gaps) |
| **Summary Agent** | Answer writer | `grounded-summary` · `step-extraction` · `record-linking` · `gap-reporting` | The cited answer |
| **Orchestrator** | Code, not an LLM | Guardrails, query analysis, evidence selection, grounding check | `AgentAnswer` returned to the caller |

```
Caller ──► POST /v1/ask ──► Orchestrator
                              │ input checks, PII/secret redaction, optional Bedrock Guardrails
                              │ query analysis: ticket ids, intent, time window, filters, acronyms
                              ▼
                       Support Agent (Claude, tool loop, ≤ N iterations)
                         skills → tools: get_ticket_by_id · find_related_records · search_incidents
                                         search_problems · search_change_requests · search_sops
                                         search_knowledge_base · handoff_to_summary_agent
                           └─► HybridSearcher: exact-id │ BM25 + k-NN (Titan V2) │ RRF │ rerank
                                               Ivanti status / priority / date filters │ relevance gates │ stale-SOP flag
                                               fallback: strict → relaxed → any source → "not found"
                         handoff brief ─ findings that name unretrieved records are dropped
                              ▼
                       Orchestrator: evidence selection (pinned ids, type diversity, token budget)
                              ▼
                       Summary Agent (Claude) ─ evidence as search_result blocks + brief → cited answer
                              ▼
                       Orchestrator: Grounding Verifier (coverage, unknown ids, truncation)
                         fail → one corrective retry → still failing → "insufficient evidence" + sources
                              ▼
Caller ◄── AgentAnswer {status, answer_markdown [n], citations, sources, confidence, trace, warnings, usage}
```

The `trace` field lists each step in order (`Orchestrator`, then `Support Agent` with each skill
and tool it used, then `Summary Agent`, and the verifier result), so callers can see how an answer
was produced.

### Measures against hallucination
- **Native citations:** evidence goes to Claude as `search_result` content blocks with
  citations turned on. Claude's citations point at exact passages, and the API renders them as
  `[n]` markers that link to a source list.
- **Deterministic verifier:** answers whose citation coverage falls below the threshold
  (default 80%) are rejected, and so are answers that name any Ivanti record (`INC-10234`,
  "incident 10234", "#10234") missing from the evidence. The orchestrator retries once with a correction note. If the retry also fails,
  the engineer gets the sources instead of an unverified summary.
- **Honest empty results:** relevance gates stop weak matches from counting as evidence.
  "Not found" is a valid answer, with suggestions for rephrasing.
- **Retrieved text is treated as untrusted data:** passages that look like instructions are
  neutralised and flagged, and the prompts tell both agents to ignore instructions found in
  results.
- **No per-user document filtering today:** every engineer can see every indexed record. Access
  groups can be added later as an index field plus one filter in `retrieval/search.py`.

### Retrieval scenarios covered
| Scenario | Handling |
|---|---|
| "Summarise incident 10234", "CR 3301", "#10234" | Ivanti references normalised to `INC-10234` / `CHG-3301` (or looked up by bare number) and fetched before the agent runs, then linked records |
| Symptom or error troubleshooting | Similar resolved incidents, known errors, and the matching SOP (diversity reserve) |
| How-to / procedure | SOP search, with section breadcrumbs and a stale-SOP warning |
| Root cause | Problem records, with a known-errors filter |
| "What changed on X" | Change requests matched on the service/application name (Ivanti Service and Category fields are boosted) within the time window, correlated with incidents |
| Status / filters | Ivanti statuses ("open" → logged, active, waiting…), priority and "last N days" parsed into filters |
| Acronyms and synonyms | Query-side expansion plus an index synonym filter |
| Over-filtered queries | Progressive relaxation, with a note telling the engineer |
| Vague question | Asks a clarifying question instead of guessing |
| Conflicting sources | Prompt rule: show both and prefer the most recently updated, with dates |
| LLM outage | Orchestrator falls back to direct hybrid search and shows sources |

## Quick start

```bash
uv sync
cp .env.example .env            # set the OpenSearch host, region and models
                                # for local runs also set ITOPS_ENV=local and ITOPS_AUTH_MODE=disabled
uv run pytest                   # no AWS or Entra needed (in-memory fakes, locally signed test tokens)
cd ui && npm test && cd ..      # UI unit tests (vitest)

aws sso login --profile itops-dev
uv run itops-ask "checkout is returning 502s, have we seen this before?"
uv run itops-api                # http://127.0.0.1:8080/docs (docs are served only with ITOPS_ENV=local)
```

```bash
# local bypass (ITOPS_ENV=local, ITOPS_AUTH_MODE=disabled): no token needed, the caller is "dev"
curl -s 127.0.0.1:8080/v1/ask -H 'content-type: application/json' \
  -d '{"question":"How do I fail over the payments database?"}' | jq .answer_markdown
# with Entra auth on, add: -H "Authorization: Bearer $TOKEN"
```

Web UI (`ui/`, React + Vite):

```bash
cd ui && npm install && npm run dev   # http://localhost:5173, proxies /api to 127.0.0.1:8080
```

In dev, Vite serves `ui/config.dev.json` at `/config.json` (`authEnabled: false`), so no sign-in runs and
the header shows a "Local mode – sign-in off" badge (`vite preview` serves the same file). `npm run build`
never includes a `config.json`; the hosting layer supplies it per environment
(template: [ui/config.example.json](ui/config.example.json)).

Hosting the built `ui/dist/`: serve `/config.json` with `Cache-Control: no-store`, serve `/redirect.html`
at the origin root (it is the Entra redirect URI), and route `/api/*` to the backend with the `/api`
prefix stripped.

### Authentication (Entra ID)

Every `/v1/*` route requires an Entra ID v2 access token (`Authorization: Bearer …`), verified in
[src/itops_agent/api/auth.py](src/itops_agent/api/auth.py): RS256 signature against the tenant's JWKS,
`aud` = API client-ID GUID, `iss`/`tid` = your tenant, `ver` = `2.0`, `azp` in the allowed clients, scope
`access_as_user` in `scp`, and app role `ITOps.User` in `roles`. Missing or invalid tokens get 401
(`WWW-Authenticate: Bearer`); a valid token without the client, scope or role gets 403 with a message
naming the reason; an unreachable Entra key endpoint gets 503 `auth_unavailable`. Today only these
auth errors use the envelope `{"error": {"code", "message", "request_id"}}`; validation errors (422)
still use FastAPI's `{"detail"}` shape. The user id in audit logs and feedback is the
token's `oid`. `/healthz` stays open. The server generates every request id and returns it in the
`X-Request-Id` response header; `X-User-Id` and client-sent `X-Request-Id` are ignored.

**Bypass rule:** `ITOPS_AUTH_MODE=disabled` is accepted only with `ITOPS_ENV=local`. Any other combination
(including an unset `ITOPS_ENV`, which defaults to `prod`) stops the API at startup. In `local` the server
binds 127.0.0.1. With `ITOPS_AUTH_MODE=entra`, the API refuses to start unless the tenant, audience and
allowed clients are set to real values (not the all-zero GUID; the audience is the GUID, not `api://…`)
and the scope and role are non-empty.

**Entra registrations** (see AD-13 in the architecture spine): one SPA registration (redirect URI
`<origin>/redirect.html`) and one API registration exposing `api://<apiAppId>/access_as_user`, with
`requestedAccessTokenVersion: 2` and the SPA pre-authorized. Define app role `ITOps.User` on the API
registration, assign the ITOps Users security group to it in the API's enterprise app, and turn on
"Assignment required". The UI's `config.json` then carries `authEnabled: true`, `tenantId`, `spaClientId`,
`apiScope` (`api://<apiAppId>/access_as_user`) and `sourceHosts` — IDs only, never secrets.

## Evaluation

Edit [eval/golden_set.yaml](eval/golden_set.yaml) with questions from your own data, then:

```bash
uv run python eval/run_eval.py
```

The runner reports source recall, MRR, status accuracy, citation coverage, unknown-id rate
(target 0) and p95 latency. Use it to tune `ITOPS_MIN_VECTOR_SCORE`,
`ITOPS_MIN_RERANK_SCORE`, `ITOPS_TOP_K` and effort levels before going live.

## Configuration

All settings use the `ITOPS_` environment prefix (see
[src/itops_agent/config.py](src/itops_agent/config.py)). The main ones:

| Setting | Default | Notes |
|---|---|---|
| `SUPPORT_MODEL` / `SUMMARY_MODEL` | `anthropic.claude-opus-5-5` | Any Bedrock Claude id, e.g. `anthropic.claude-sonnet-5-5` |
| `SUPPORT_EFFORT` / `SUMMARY_EFFORT` | `medium` / `high` | Controls thinking depth and cost |
| `INTENT_CLASSIFIER_ENABLED` | `true` | LLM intent classification after the regex analyzer; `false` = regex only |
| `INTENT_MODEL` / `INTENT_EFFORT` | `anthropic.claude-haiku-5-5` / `low` | Intent classifier model and effort |
| `INTENT_MAX_TOKENS` / `INTENT_TIMEOUT_S` | `2048` / `15.0` | Classifier output budget (includes thinking) and timeout |
| `REFUSAL_FALLBACK_MODELS` | `["anthropic.claude-opus-4-8"]` | Client-side refusal fallback; `[]` turns it off |
| `HYBRID_MODE` | `rrf` | `pipeline` uses the OpenSearch normalization pipeline |
| `MIN_CITATION_COVERAGE` | `0.8` | Verifier threshold |
| `OPENSEARCH_SERVICE` | `es` | `aoss` for OpenSearch Serverless |
| `ENV` | `prod` | `local` / `dev` / `prod`; `local` binds 127.0.0.1 and serves `/docs` |
| `AUTH_MODE` | `entra` | `disabled` = local-only bypass (requires `ENV=local`) |
| `AUTH_TENANT_ID` / `AUTH_AUDIENCE` | — | Entra tenant ID / API app client-ID GUID (required with `entra`) |
| `AUTH_ALLOWED_CLIENTS` | — | Allowed `azp` values (the SPA client ID); comma-separated or JSON list |
| `AUTH_SCOPE` / `AUTH_ROLE` | `access_as_user` / `ITOps.User` | Required scope and app role |

## Layout

```
src/itops_agent/
  orchestrator.py          pipeline + every exit path → AgentAnswer(status=…)
  agents/                  personas.py (personas + skills) · support_agent.py · summary_agent.py · llm.py (Bedrock adapter)
  tools/knowledge_tools.py 7 strict tools → search_result blocks; EvidenceStore
  retrieval/               query_analyzer.py · search.py (hybrid) · context.py · clients.py (AWS adapters)
  grounding/verifier.py    deterministic grounding checks
  guardrails/              redaction, injection screening, Bedrock Guardrails
  api/ · cli.py · observability/
infra/opensearch/          index contract, mapping, hybrid pipeline
infra/iam/policy.json      least-privilege example (fill in ACCOUNT_ID/REGION; confirm action names for your account)
eval/                      golden set + metrics runner
tests/                     unit and end-to-end tests with fakes
```
