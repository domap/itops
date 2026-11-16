# Rubric Review — Architecture Spine, 2026-11-07 update (SSO web UI)

- **Reviewer:** fresh-context architecture reviewer
- **Date:** 2026-11-07
- **Target:** `architecture.md` (AD-4 amended, AD-12..AD-17, Structural Seed, Conventions/Stack/Deferred)
- **Code checked:** `ui/src/{api.ts,App.tsx,types.ts}`, `ui/vite.config.ts`, `ui/package.json`, `src/itops_agent/{api/app.py,models.py,orchestrator.py,config.py,cli.py}`, `Dockerfile`, `infra/iam/policy.json`
- **External checks:** npm (`@azure/msal-browser` 5.29.0, `@azure/msal-react` 5.8.1 with peer `react ^19.2.1`, `aws-cdk-lib` 2.275.0), PyPI (PyJWT 2.15.1), AWS docs for CloudFront VPC origins.

## Verdict

The update is strong on the auth and edge contract. AD-12/13/14/15 are specific, enforceable and match the verified library versions. It is **not yet a complete build substrate**, for three reasons. (1) The operational envelope (monitoring and alarms, rollback, secrets, image delivery, network egress) is mostly undecided and not listed as deferred. (2) Two AWS facts break AD-15/AD-17 as written: the VPC-origin security-group ordering and the internet-gateway/AZ prerequisites. (3) The streaming and error contracts leave divergence points between the API, orchestrator and UI stories, and these clash with the existing code.

Checklist summary:

| Criterion | Result |
| --- | --- |
| Fixes the real divergence points, misses none | Partial: step emission, error envelope, stream error semantics, local-dev auth and UI 401/403 handling are open |
| Every Rule enforceable and prevents its divergence | Mostly. AD-15's SG rule cannot be built as stated; AD-13's `disabled` mode has no guard |
| Nothing deferred can let two units diverge | Mostly OK. "Custom domain" interacts with Entra redirect URIs and prod go-live |
| Named tech verified-current | Yes (all versions checked). Minor: React floor is below the codebase, Dockerfile uv is below the Stack floor |
| Ratifies the brownfield code | Partial: error envelope and request-id conventions contradict `app.py`/`api.ts` with no migration rule |
| Operational envelope decided/deferred/open | **No**: alarms, rollback, secrets, ECR/image, egress, log retention and sizing are absent |

---

## Findings

### F1 — HIGH — AD-15 / AD-17: the ALB security-group rule can't be built in the stated stack order
**Problem.** AD-15 says "the ALB security group admits only the CloudFront VPC-origins service group". AWS documents that `CloudFront-VPCOrigins-Service-SG` exists only *after* the VPC origin is created, and AD-17 puts the VPC origin in `WebStack`. Two outcomes follow. If `ApiStack` owns the ALB SG and `WebStack` depends on `ApiStack` for the ALB ARN, the ingress rule needs a value that `WebStack` creates later, which is a circular cross-stack dependency. Or a first deploy succeeds with no ingress and every `/api/*` call returns 502. Two stories (Api/Web stacks) will each solve this differently.
**Fix.** Amend AD-15: "Ingress to the ALB SG uses the managed prefix list `com.amazonaws.global.cloudfront.origin-facing` at first deploy (ApiStack). Tightening to `CloudFront-VPCOrigins-Service-SG` is a follow-up `CfnSecurityGroupIngress` owned by WebStack, which looks up the service SG after the VPC origin exists." Or state explicitly that WebStack owns the ingress rule on the ALB SG, and fix the dependency direction (WebStack → ApiStack only).

### F2 — HIGH — AD-17 / Structural Seed: unstated VPC prerequisites (IGW, egress, AZ exclusion)
**Problem.** `Vpc.from_lookup` imports "the existing VPC", but the spine never says what that VPC must provide:
- CloudFront VPC origins **require an internet gateway attached to the VPC** (AWS docs), even though traffic doesn't route through it.
- The API in private subnets must reach `login.microsoftonline.com` for JWKS (AD-13). It must also reach Bedrock, Bedrock Mantle and OpenSearch. That needs a NAT gateway or VPC interface endpoints, and Entra needs NAT or a proxy because no endpoint exists for it. Without this, every request fails with 401/500.
- In `us-east-1` (the `config.py` default), VPC origins **don't support AZ `use1-az3`**. An ALB with a subnet there can't be a VPC origin.
**Fix.** Add a "VPC prerequisites" bullet to AD-17: IGW attached; private subnets with NAT egress (or a named egress proxy) for Entra JWKS; interface endpoints for `bedrock-runtime`, `bedrock-mantle`, `ecr.api`/`ecr.dkr`, `logs`, `s3` (gateway) and OpenSearch reachability (SG rule on the domain/collection owned outside CDK: say who adds it); ALB subnets exclude `use1-az3`. Add an assertion test in the CDK story that the selected subnets aren't in excluded AZs.

### F3 — HIGH — Operational envelope: monitoring, alarms and rollback undecided and not deferred
**Problem.** The Structural Seed shows only "CloudWatch Logs". The spine decides nothing (and defers nothing) on:
- alarms: ALB 5xx/target 5xx, unhealthy hosts, Fargate task restarts, p95 latency, CloudFront 5xx rate, Bedrock throttling, JWKS fetch failures/401 spikes
- dashboards, log-group retention, CloudFront/ALB access logs
- ECS sizing and autoscaling
- rollback for the API (ECS deployment circuit breaker with rollback? previous task definition?) and for the SPA (S3 versioning? keep the previous build's `assets/*` so cached `index.html` versions still resolve?)

These are per-environment build choices that the CDK stories will otherwise make ad hoc, differently in ApiStack vs WebStack.
**Fix.** Add **AD-18 — Operations** (or extend AD-17):
- ECS `circuitBreaker: { rollback: true }`, min 2 tasks across 2 AZs, ALB health check `/healthz`.
- Log groups retained N days (e.g. 90 prod / 14 dev).
- A named minimum alarm set to an SNS topic per env.
- Web deploys are additive: `BucketDeployment` with `prune: false` for `assets/*`, plus S3 versioning; rollback = redeploy the previous artifact.
- CloudFront standard logs to a log bucket.

Anything not wanted now goes under **Deferred** with a trigger, the way WAF is.

### F4 — HIGH — AD-16: step emission and threading unspecified against the real orchestrator
**Problem.** `Orchestrator.ask` is synchronous and runs via `run_in_threadpool`. Trace steps are appended in several places: the local `step()`, `support_agent.run(..., trace)` which mutates the list directly, and the Summary Agent append at L179. "An optional `on_step` callback" doesn't say:
- that *all* appenders must route through it (otherwise Support Agent steps never stream)
- how a worker thread hands events to the async NDJSON generator (queue + `anyio.from_thread`/`asyncio.Queue` via `call_soon_threadsafe`)
- what happens on client disconnect: the orchestrator keeps running and burning Bedrock tokens

The API story and the orchestrator/agent stories will diverge.
**Fix.** Amend AD-16:
- "Trace is recorded only through a `TraceRecorder` (in `models.py` or `orchestrator.py`) whose `add(step)` appends and invokes `on_step`. Agents receive the recorder, never a raw list."
- "`/v1/ask/stream` runs `ask` in a worker thread and bridges steps through an `asyncio.Queue` with `loop.call_soon_threadsafe`. The first line (heartbeat) is flushed within 1 s. On disconnect the generator sets a cancel flag checked between orchestrator stages."
- Response headers: `Cache-Control: no-cache`, `Content-Type: application/x-ndjson`, and no GZip middleware.

### F5 — MEDIUM — AD-16 / Conventions: `answer` with `status=error` vs `error` event is ambiguous
**Problem.** The orchestrator already returns `AgentAnswer(status=error)` on handled failures. The spine also defines a terminal `{"type":"error"}` event with no code vocabulary. The UI and API stories will disagree on which to emit or handle, and on what `code` values exist.
**Fix.** State: "Any outcome the Orchestrator returns, including `status=error`, is an `answer` event. The `error` event is only for unhandled exceptions after the stream has started. Codes: `internal`, `timeout`, `cancelled`. Pre-stream failures (401/403/422) are ordinary HTTP error responses." Add the event union to `ui/src/types.ts` under the "types mirror" convention.

### F6 — MEDIUM — Conventions (Errors, IDs) contradict existing code with no migration rule
**Problem.**
- The spine mandates `{"error": {"code","message","request_id"}}`. `app.py` uses FastAPI defaults (`{"detail": ...}` for 422/HTTPException), and `ui/src/api.ts::readError` parses `detail`. If AD-13 raises `HTTPException(401)`, the result is `detail`, not the envelope.
- The IDs convention says `request_id` UUID4, but `app.py` uses `uuid4().hex` and **accepts a client-supplied `X-Request-Id`**, which through CloudFront becomes a log-spoofing vector.
**Fix.** Add a rule: "`api/app.py` registers exception handlers for `HTTPException` and `RequestValidationError` that emit the error envelope (validation code `invalid_request`). `api.ts` parses only the envelope." Decide the request-id form (hyphenated UUID4 or hex, pick one) and whether inbound `X-Request-Id` is honoured. Recommend: ignore it from the edge and always generate it server-side.

### F7 — MEDIUM — AD-12: UI 401/403 handling can loop or mislead
**Problem.** "On a 401 from the API, call `acquireTokenRedirect`." A persistent 401 (wrong `aud`, clock skew, tenant mismatch) causes an infinite redirect loop. 403 (no `ITOps.User` role, the expected state for unassigned users if "Assignment required" ends up only on the API app) has no defined UI behaviour. Also, a redirect discards the in-flight question.
**Fix.** "Redirect at most once per question: keep a `sessionStorage` flag with the pending question and restore it after return. A second 401 shows a 'sign-in failed' screen with the `request_id`. 403 (`forbidden`) shows a 'no access — request ITOps.User via <group>' screen and never redirects."

### F8 — MEDIUM — AD-13: `ITOPS_AUTH_MODE=disabled` has no deployment guard; local-dev UI story undefined
**Problem.** `disabled` returns `UserContext(user_id="dev")` with only a warning. Nothing stops a mis-set env var in Fargate from opening the API. Also, the spine doesn't say how the UI runs locally: does it need a real tenant and a local `config.json` (served from `ui/public/`?), or is there an auth-off UI mode? The UI-auth and API-auth stories will each invent one.
**Fix.** Amend AD-13: "CDK always sets `ITOPS_AUTH_MODE=entra`, and the CDK test asserts it. The app refuses to start with `disabled` unless `ITOPS_ENV=local`." Amend AD-12: "Local dev uses the `dev` Entra registrations with `http://localhost:5173/redirect.html` registered. `ui/public/config.json` is git-ignored and generated from `.env` (or a committed `config.local.example.json`). There is no auth-off UI mode."

### F9 — MEDIUM — Secrets and per-environment config not decided for the deployed API
**Problem.** "No secrets in code; AWS creds from role chain" covers AWS. But `config.py` still supports `bedrock_api_key` and `opensearch_password` (`SecretStr`), and AD-17 doesn't say how ECS task settings arrive: plain env in the task definition, SSM Parameter Store, or Secrets Manager. Nor does it say whether `basic` OpenSearch auth or Bedrock API keys are allowed in deployed envs.
**Fix.** Add to AD-17: "Deployed envs use `opensearch_auth=sigv4` and no Bedrock API key; both are local-only, and CDK asserts they're unset. Non-secret settings are task env vars from CDK context per env. Any future secret is a Secrets Manager reference via `ecs.Secret`, never a plain env var."

### F10 — MEDIUM — AD-17: container image delivery and Fargate shape unstated
**Problem.** It doesn't say whether ApiStack builds the image with `ContainerImage.from_asset` (CDK asset ECR repo, Docker on the deploy workstation) or deploys a tagged image from a named ECR repo. This decides rollback (F3), the promotion story for prod, and architecture. The Dockerfile has no platform pin, so a laptop on Apple silicon builds arm64 unless Fargate is set to ARM64.
**Fix.** Decide one: "Image built from the repo `Dockerfile` via `from_asset`, platform `linux/arm64`, Fargate `ARM64` runtime platform; the same image digest is promoted dev → prod." Or name an ECR repo with immutable tags.

### F11 — MEDIUM — AD-15: `/v1/ask` through CloudFront will time out; who may call it is unstated
**Problem.** AD-16 keeps plain `/v1/ask` "for the CLI and service callers". But the CLI is in-process (`cli.py` builds the container directly), and the internal ALB is reachable only via CloudFront, where a non-streaming ask longer than 60 s returns 504. The current `ui/src/api.ts` calls `/v1/ask`. The UI story could keep using it and pass in dev (the Vite proxy has 300 s) but fail in AWS.
**Fix.** State: "The UI uses only `/v1/ask/stream`. `/v1/ask` is for in-VPC service callers that hit the ALB directly (name the SG that may reach it) and is not supported through CloudFront." Optionally have the `strip-api` function return 404 for `/api/v1/ask`.

### F12 — LOW — Design Paradigm diagram and layer diagram are stale
**Problem.** The pipeline diagram's entry node still reads "Ask + gateway identity". The dependency diagram has no `api/auth.py`, and doesn't show that `ui/` and `infra/cdk/` import nothing from `src/`.
**Fix.** Change the node to "Ask + verified Entra identity (api/auth.py)". Add `api --> auth` and a note that `ui/` and `infra/cdk/` are separate build units with no Python import edge into `itops_agent` (CDK reads only `infra/iam/policy.json`).

### F13 — LOW — Stack floors lag the codebase
**Problem.** The spine says React `^19.2.1`; `ui/package.json` has `^19.3.1`. That isn't contradictory, but it's stale. The spine says `uv ≥0.12`, but the `Dockerfile` copies `uv:0.9.7`, so the brownfield breaks the Stack. TypeScript is listed only as "strict", while the repo uses TypeScript `^7.0.2` and `marked`/`dompurify` (relevant to CSP and XSS) aren't named.
**Fix.** React `^19.3.1` (still satisfies msal-react's peer `^19.2.1`). Either bump the Dockerfile uv or lower the floor. Add TypeScript 7.x and `marked`/`dompurify` (the answer markdown is sanitized with DOMPurify before render) to Stack/Conventions.

### F14 — LOW — Deferred "Custom domain" is a hidden prod go-live dependency
**Problem.** "Use the CloudFront default domain in `dev`" implies prod needs the custom domain, but no owner or trigger is given. Entra redirect URIs and `config.json` `apiBase` change with the domain.
**Fix.** State whether prod may launch on the default domain. If not, list the custom domain as an open question blocking prod, with the Entra redirect-URI update in the runbook.

### F15 — LOW — AD-13 minor tightening
**Problem.** The rule omits that `ITOps.Admin` holders without `ITOps.User` get 403. It also doesn't say that `/healthz` (version string) is public through CloudFront.
**Fix.** Either "Admin implies User" (accept either role) or say explicitly that Admin users must also be assigned User. Either accept `/healthz` exposure or block `/api/healthz` at the edge and keep `/healthz` for the ALB health check only.

---

## Verified as correct / well-fixed

- Package versions are current: msal-browser 5.29.0, msal-react 5.8.1 (peer `react ^19.2.1`, `msal-browser ^5.29.0`), PyJWT 2.15.1, aws-cdk-lib 2.275.0.
- AD-13 claim checks are correct for v2 access tokens: `aud` = GUID, `iss` v2.0, `requestedAccessTokenVersion: 2`.
- AD-14: OAC instead of OAI, a CloudFront Function rewrite instead of custom error responses, and correct cache headers.
- AD-15: the dev proxy prefix rewrite matches the existing `ui/vite.config.ts` (it ratifies the code).
- AD-16: the spike gate and the named fallback (jobs + DynamoDB) are good practice. `fetch` + reader instead of `EventSource` is correct.
- AD-4 amendment: it keeps the central-filter seam and correctly retires `X-User-Id`. `UserContext` needs a `roles` field and the `"anonymous"` default must be removed. The AD-13 story should say so explicitly.
