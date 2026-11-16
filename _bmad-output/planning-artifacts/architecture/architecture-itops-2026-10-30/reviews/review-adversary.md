---
review: adversarial (compliant-but-incompatible pairs)
target: architecture.md (2026-11-07 additions: AD-4 amended, AD-12..AD-17, conventions, structural seed)
date: 2026-11-07
reviewer: fresh-context adversary
---

# Adversarial Review: Compliant but Incompatible Units

**Verdict:** The web additions point the right way, but they are not yet a build substrate. At least five pairs of next-level units can each follow AD-12..AD-17 to the letter and still fail on first deploy or first sign-in. The causes are string formats left unpinned (scope, audience, apiBase), resources without one owner (config.json, ALB ingress, bucket contents), and timing between layers that no AD covers (keep-alive, the stream's error paths, the step callback's thread). All of these can be closed with small, exact AD amendments, given below.

Method: for each finding, two units one level down (stories or runbooks) are built so that both obey every AD literally. The divergence is shown, then the AD text that closes it. Code grounding comes from the current `ui/src/api.ts`, `ui/vite.config.ts`, `api/app.py`, `api/server.py`, `orchestrator.py`, `agents/support_agent.py`, `cli.py` and `Dockerfile`.

Severity: **High** = deploy or sign-in fails, or a security property is lost. **Medium** = a user-visible defect or rework across stories. **Low** = drift or hygiene.

---

## F1 — High — Two writers to one bucket: `config.json` and per-file Cache-Control vs `BucketDeployment` prune
**Units:** *CDK WebStack story* vs *UI auth story (dev config)*. A second WebStack trap sits inside the first.

- AD-17 says WebStack "uploads the build with per-file Cache-Control and writes `config.json`". In CDK, one `BucketDeployment` applies one `cacheControl` to every file it deploys. So AD-14's three Cache-Control classes need at least three deployments (assets, `index.html`+`config.json`, `redirect.html`). `BucketDeployment` defaults to `prune: true`, so each deployment deletes the files the others wrote. The last one to run wins, and the site loses `index.html` or its assets. Every deployment complies with AD-14 and AD-17.
- The UI auth story must make `/config.json` work under `vite dev` (AD-12 says to fetch it before MSAL starts). The natural move is `ui/public/config.json`. Vite copies `public/` into `dist/`, so the build artifact now *contains* a dev `config.json`. The WebStack asset deployment uploads it, and it either overwrites the per-env file or is overwritten by it, depending on deployment order. AD-12 says "one build artifact promoted across environments" and does not forbid this.

**Close (AD-14 / AD-17 amendment):**
> **Bucket contents have one writer: WebStack.** The build artifact (`ui/dist/`) must not contain `config.json`. `ui/public/` never holds it, and the dev value lives in `ui/config.local.json`, served by a Vite dev-only middleware at `/config.json` and git-ignored. WebStack uses exactly three `BucketDeployment`s, all `prune: false`: (1) `assets/**` with `immutable`, (2) `index.html` + `config.json` (the latter from `Source.jsonData`) with `no-cache`, (3) `redirect.html` with `no-store`. Deployment (1) runs first; (2) and (3) depend on it. Old hashed assets are never deleted by deploys.

---

## F2 — High — Scope and audience strings have three plausible spellings, and the values have two owners
**Units:** *Entra runbook + CDK ApiStack story* vs *API auth story* (and *CDK WebStack story* for `apiScope`).

- AD-13 requires "`access_as_user` in `scp`" and sets `ITOPS_AUTH_SCOPE`. The `scp` claim holds the **short** name (`access_as_user`). The SPA requests the **full** URI (`api://<id>/access_as_user`, per AD-12 `apiScope`). An ApiStack story that sets `ITOPS_AUTH_SCOPE=api://<id>/access_as_user` ("same value as config.json") complies, and then every request gets a 403.
- AD-13 says `aud` is "the API client-ID GUID". The runbook also creates the App ID URI `api://<api-app-id>`. An operator can paste either into `ITOPS_AUTH_AUDIENCE`. With `requestedAccessTokenVersion: 2`, only the GUID matches. If the runbook lets the App ID URI be a custom `api://itops-prod` URI (allowed by Entra and not forbidden by AD-13), AD-12's `apiScope` and the API audience come apart again.
- `tenantId` appears in both `config.json` (WebStack) and `ITOPS_AUTH_TENANT_ID` (ApiStack). Two stacks fed by two unnamed CDK context keys can drift between environments. Nothing says where `spaClientId` and the API client ID enter CDK.

**Close (AD-13 + AD-17 amendment):**
> **One Entra record per environment.** `infra/cdk/app.py` reads the context key `itops:<env>` = `{tenantId, spaClientId, apiClientId}`, filled in from the runbook's output table, and passes it to both stacks. Derived values are fixed: `config.json.apiScope = "api://{apiClientId}/access_as_user"`. In ApiStack, `ITOPS_AUTH_AUDIENCE = apiClientId` (the GUID, never the URI) and `ITOPS_AUTH_TENANT_ID = tenantId`. `ITOPS_AUTH_SCOPE` defaults to `access_as_user` (short name, matched as one space-separated token of `scp`), and `ITOPS_AUTH_ROLE` defaults to `ITOps.User`. Neither default is overridden per environment. The App ID URI must be exactly `api://{apiClientId}`.

---

## F3 — High — The role is required in the API token, but the app it is assigned on is "deferred"
**Units:** *Entra runbook* vs *API auth story*.

- The Deferred list says to settle where "Assignment required" goes in a tenant test, and claims "AD-13 already enforces the role in the API either way". That claim is false in one branch. The `roles` claim in a delegated access token for the API contains only roles **defined on the API app registration and assigned on the API's enterprise app**. A runbook that defines or assigns `ITOps.User` on the SPA app complies with AD-13's wording ("app role `ITOps.User` is assigned to security groups"). The API token then never carries `roles`, and every user gets a 403.
- The research also puts app roles on the API ("Define app roles on the API"), but the spine does not say so.

**Close (AD-13 amendment; remove the "either way" sentence from Deferred):**
> App roles `ITOps.User` / `ITOps.Admin` are defined on the **API** registration, and groups are assigned to them on the **API** enterprise application. That is the only place `roles` in the API token comes from. "Assignment required" is on for the API enterprise app (mandatory). Only its placement on the SPA app is deferred.

---

## F4 — High — The ALB ingress rule has no owner, and the stack deploy order is circular
**Units:** *CDK ApiStack story* vs *CDK WebStack story*.

- AD-15 says "the ALB security group admits only the CloudFront VPC-origins service group". AD-17 puts the ALB in ApiStack and the VPC origin in WebStack. AWS creates the managed `CloudFront-VPCOrigins-Service-SG` in the VPC only when the first VPC origin is created, which happens in WebStack. ApiStack is deployed first, because WebStack needs the ALB ARN for the VPC origin, so it cannot reference that SG. If ApiStack adds the rule, the first deploy fails. If WebStack adds it, ApiStack's "admits only" SG is modified from another stack. Both stories comply.
- **Protocol.** An ApiStack story can build an HTTPS:443 listener ("secure by default"). A WebStack story can set the VPC origin to `https-only`. The internal ALB's `*.elb.amazonaws.com` name cannot hold an ACM certificate that CloudFront will validate, so the result is a 502. If one side uses HTTP:80 and the other HTTPS, the result is also a failure.

**Close (AD-15 amendment):**
> **ApiStack** owns the ALB, its SG (no ingress rules from ApiStack) and the task SG (ingress only from the ALB SG on the container port 8080). It exports the ALB ARN and SG ID. **WebStack** owns the VPC origin and adds the single ingress rule to the imported ALB SG: TCP 80 from the CloudFront VPC-origins SG, looked up after the VPC origin exists. ApiStack deploys first. The listener is HTTP:80 and the VPC origin protocol is `http-only` until a custom domain with a certificate exists (see Deferred).

---

## F5 — High — ALB idle timeout 120 s vs uvicorn keep-alive 5 s causes intermittent 502s
**Units:** *CDK ApiStack story* vs *API server/streaming story*.

- AD-15 fixes the ALB idle timeout at 120 s. `api/server.py` runs `uvicorn.run(...)` with the default `timeout_keep_alive=5`. The ALB keeps idle upstream connections for up to 120 s, while uvicorn closes them after 5 s. The ALB then sends the next request onto a closed socket, and the user sees a 502. This is a well-known ALB failure mode. Both units comply, because the spine never mentions the backend keep-alive.

**Close (AD-15 amendment):**
> The backend keep-alive must exceed the ALB idle timeout: `itops-api` runs uvicorn with `timeout_keep_alive=125` (ALB idle 120 s). The CloudFront origin keep-alive stays below the ALB idle timeout.

---

## F6 — Medium — `on_step` is under-specified: thread, sync vs async, and steps that bypass it
**Units:** *Orchestrator streaming story* vs *API streaming endpoint story*.

- `Orchestrator.ask` is synchronous and runs in the threadpool (`api/app.py`). One story implements `on_step: Callable[[AgentStep], None]` and calls it from the worker thread. The other writes an `async def on_step` that does `await queue.put(...)`. The coroutine is never awaited, or `asyncio.Queue` is touched from a non-loop thread. No step arrives, or the result is a race.
- In the code today, the Support Agent appends to the shared `trace` list directly (`support_agent.py:129,206`, called with `trace` at `orchestrator.py:140`), and so does the Summary step (`orchestrator.py:179`). An orchestrator story that wires `on_step` into its local `step()` helper complies with AD-16 ("reports steps through an optional `on_step` callback"), but the stream then omits every agent step.
- Heartbeats need the endpoint to multiplex a timer with the step queue. Nothing says that the first byte must leave immediately. Until it does, CloudFront's 60 s response timeout and the ALB both count time-to-first-byte.

**Close (AD-16 amendment):**
> Steps are recorded in exactly one place: a `Trace` object (in `models.py` or `orchestrator.py`) whose `append()` stores the step and calls `on_step`. Agents receive the `Trace`, never a bare list. `on_step` is `Callable[[AgentStep], None]`, synchronous, called on the orchestrator's worker thread, and must not block. The endpoint bridges it with `loop.call_soon_threadsafe(queue.put_nowait, step)`. The endpoint writes a `heartbeat` line immediately after the headers, then at least every 10 s.

---

## F7 — Medium — Terminal semantics of the stream: `answer` with `status:error` vs an `error` event, a truncated stream, and disconnect
**Units:** *API streaming endpoint story* vs *UI streaming client story*.

- The Orchestrator's contract is that "every exit path returns an AgentAnswer with an explicit status" (`orchestrator.py:11`), including `status=error`. One API story emits `{"type":"answer"}` for orchestrator errors and reserves `{"type":"error"}` for crashes. Another wraps all failures as `error` events. A UI story that only renders `error` events for failures shows a blank "answer" for one of them. Both API stories comply.
- The `error.code` vocabulary for in-band errors is undefined. So is whether `request_id` there equals the one in later feedback.
- **After the 200 headers are sent**, a CloudFront 504 or ALB reset gives the reader EOF with no terminal event. AD-16's "exactly one final" holds only for the API, and the UI has no rule for this case.
- **Client abort.** The UI aborts the `fetch`, but the worker thread keeps running the Support and Summary agents (Bedrock spend) to completion. There is no rule for this.
- The event shape has no Pydantic model, so `ui/src/types.ts` ("mirror `models.py`") has nothing to mirror. Two hand-written shapes will drift.

**Close (AD-16 amendment):**
> Events are a Pydantic discriminated union `StreamEvent` in `models.py`, mirrored in `types.ts`. Any outcome the Orchestrator returns, including `status=error`, is an `answer` event. An `error` event is only for exceptions escaping the Orchestrator, with `code` ∈ {`internal`, `timeout`} and the same `request_id` as the request. Auth and validation failures happen before streaming and use HTTP status plus the error envelope. The UI treats EOF without a terminal event as `{"code":"stream_interrupted"}`, offers a retry, and never resends automatically. On client disconnect, the endpoint sets a cancel flag that the Orchestrator checks between steps and stops at.

---

## F8 — Medium — The error envelope vs FastAPI defaults and CloudFront/S3 error bodies
**Units:** *API auth story* vs *UI api.ts story*.

- Conventions: "API errors as `{"error":{code,message,request_id}}`". An auth story that raises `HTTPException(401)` complies in spirit, but FastAPI renders `{"detail": ...}`, and so does every 422 validation error. Today's `ui/src/api.ts` parses `detail`. A new UI story parses only `error.code`. Neither is wrong by the spine.
- Through CloudFront, a 502/504 arrives with a CloudFront HTML body. The 403 from S3 (OAC, missing key) is XML. A UI that calls `res.json()` on every non-OK response throws.

**Close (Conventions → Errors):**
> `api/app.py` installs exception handlers so that **every** non-2xx JSON response, including `HTTPException`, `RequestValidationError` (code `invalid_request`, 422) and unhandled errors (`internal`, 500), uses the envelope, and FastAPI's `detail` never reaches clients. `ui/src/api.ts` maps a non-JSON or non-envelope body to `{code:"upstream_unavailable"}` by HTTP status.

---

## F9 — Medium — A 401 means redirect, which can loop. 403 and AADSTS50105 are unhandled
**Units:** *UI auth story* vs *API auth story / Entra runbook*.

- AD-12: "on a 401 from the API, call `acquireTokenRedirect`." If the API rejects a token that MSAL considers valid, for example because the audience is misconfigured (F2) or because of clock skew, the redirect returns with SSO and `acquireTokenSilent` serves the same cached token. The result is another 401 and an infinite redirect loop. Both units comply.
- AD-12 says nothing about a 403 (no role). A UI story could treat any non-OK response as "re-auth".
- With "Assignment required" on the API app (F3), an unassigned user gets `AADSTS50105` back from the redirect. That is not an `InteractionRequiredAuthError`, so its handling is undefined.
- A redirect also discards the in-flight question.

**Close (AD-12 amendment):**
> On a 401: retry once with `acquireTokenSilent({forceRefresh:true})`. If that call is also rejected, `acquireTokenRedirect` at most once per page load (guard flag in `sessionStorage`), after saving the pending question in `sessionStorage`. On a second 401, show "Sign-in failed". On a 403, or on a redirect result with `AADSTS50105`, show a static "You don't have access to IT Ops Assistant" view and never redirect.

---

## F10 — Medium — `/v1/ask` "for the CLI and service callers" is unreachable by both
**Units:** *Ask API story (keeps `/v1/ask`)* vs *CDK/AD-15 network + AD-13 auth*.

- `cli.py` calls `build_orchestrator()` in-process, so it never uses HTTP.
- A service caller would use client-credentials tokens. These carry `roles` but no `scp` and no user `oid`, and AD-13 requires `access_as_user` in `scp`, so the result is always a 403. Network-wise, the ALB is internal and its SG admits only CloudFront (AD-15), so an in-VPC caller cannot reach it. Two stories ("service integration" and "ALB lockdown") both comply and contradict each other.

**Close (AD-16 / AD-13 amendment):**
> `POST /v1/ask` exists for the eval harness and for tests through CloudFront with a user token. There are no service (app-only) callers in v1, so app-only tokens are rejected by design. `cli.py` runs in-process and is unaffected by AD-13.

---

## F11 — Medium — `apiBase` in `config.json` vs "the UI always calls the relative path `/api/v1/...`"
**Units:** *UI api.ts story* vs *CDK WebStack story*.

- AD-12 lists the key `apiBase`, and AD-15 says the path is always relative `/api/v1`. WebStack could write `apiBase: "/api"`, `""`, or `"https://dxxxx.cloudfront.net/api"`. A UI could build `${apiBase}/api/v1/ask` (giving `/api/api/v1`), or `${apiBase}/v1/ask` against `""` (giving `/v1/ask`, which hits the default behavior, then `spa-rewrite`, then `index.html` returned as a 200 to a POST). An absolute value would also break the CSP `connect-src 'self'`. Today's code uses `BASE = "/api"` plus `/v1/...`.

**Close (AD-12 + AD-15):**
> Drop `apiBase` from `config.json`. Its keys are exactly `{tenantId, spaClientId, apiScope}`. `ui/src/api.ts` holds the constant `API_BASE = "/api"` and calls `${API_BASE}/v1/...`. The health probe is `/api/healthz`.

---

## F12 — Low — `request_id` format and who mints it
**Units:** *API streaming story* vs *logging/feedback convention*.

- The convention says "`request_id` UUID4", but the code uses `uuid4().hex` (no hyphens) and accepts the client's `X-Request-Id`, which CloudFront forwards (AllViewerExceptHostHeader). A browser can choose or collide request IDs in audit logs and feedback. With streaming, the UI needs the ID before the `answer` event to correlate interrupted streams (F7).

**Close (Conventions → IDs):**
> The API always mints `request_id` as a hyphenated UUID4 and ignores the inbound `X-Request-Id` (it may be logged as `client_request_id`). It returns the ID in the `X-Request-Id` response header on every `/v1/*` response, including stream responses, before the first line.

---

## F13 — Low — Token acquisition: "only `api.ts` attaches tokens" vs "auth code only in `ui/src/auth/`"
**Units:** *UI auth story* vs *UI api.ts story*.

- One story exports `getAccessToken()` from `auth/`, while the other imports the MSAL instance and calls `acquireTokenSilent` inside `api.ts` (AD-12 literally puts the call there). Both claim compliance, and the result is duplicate account selection and active-account logic.

**Close (AD-12):**
> `ui/src/auth/` exports `getAccessToken(): Promise<string>`, which handles silent acquisition, the active account and the F9 recovery. `api.ts` is the only caller of it and the only code that sets `Authorization`. No other module imports `@azure/msal-browser`.

---

## F14 — Low — Response headers and caching for `/api/*` have no owner; `/api/healthz` is public
**Units:** *CDK WebStack story* vs *API story*.

- AD-14 defines `itops-web` for the default behavior and `itops-bridge` for `/redirect.html`, but leaves `/api/*` unstated. HSTS and nosniff may or may not apply. Cache-Control on API responses is set by nobody, and an intermediary or the browser could cache an answer page. `/api/healthz` exposes `version` to the internet without auth.

**Close (AD-15):**
> The `/api/*` behavior uses policy `itops-api`: HSTS and nosniff, `Cache-Control: no-store` (override on), and no CSP. The API itself sends `Cache-Control: no-store` on `/v1/*`. `/healthz` returns `{"status":"ok"}` only; version goes in logs.

---

## F15 — Low — Deploys cut streams; `disabled` auth mode has no role semantics or prod guard
- An ECS rolling deploy sends SIGTERM to tasks after the default 30 s `stopTimeout`, killing in-flight streams that can run for minutes. Set ALB deregistration delay = ECS `stopTimeout` = 120 s, and give uvicorn a graceful shutdown that lets the current orchestrations finish.
- `ITOPS_AUTH_MODE=disabled` yields `UserContext(user_id="dev")` without saying what `roles` contains, so a role-gate story may 403 its own dev mode. Close: `disabled` yields `roles=["ITOps.User"]`, and ApiStack asserts at synth time that `ITOPS_AUTH_MODE` is unset or `entra`.

---

## Summary of AD text changes

| AD / section | Change |
| --- | --- |
| AD-12 | Drop `apiBase`; `getAccessToken()` in `auth/`; 401 retry with forceRefresh, then one guarded redirect; 403 and AADSTS50105 show a no-access view |
| AD-13 | Exact strings: aud = GUID, scope short name, App ID URI `api://{apiClientId}`; roles defined and assigned on the API app; disabled-mode roles |
| AD-14 / AD-17 | WebStack is the only writer to the bucket; three `BucketDeployment`s with `prune:false`; `config.json` never in `dist/`; one `itops:<env>` context record |
| AD-15 | ApiStack/WebStack SG ownership and deploy order; HTTP:80 / `http-only`; uvicorn keep-alive 125 s; `itops-api` headers policy; graceful drain |
| AD-16 | `Trace` object as the single recording point; sync `on_step` bridged thread-safely; heartbeat first; `StreamEvent` model; `answer` vs `error` split; EOF and disconnect handling; `/v1/ask` callers clarified |
| Conventions | Envelope enforced via exception handlers; UUID4 `request_id` minted server-side and echoed in a header |
