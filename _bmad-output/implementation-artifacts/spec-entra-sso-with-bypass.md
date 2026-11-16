---
title: 'Entra ID sign-in (UI) and token verification (API), with a local-only bypass flag'
type: 'feature'
created: '2026-11-08'
status: 'done'
route: 'dispatch'
review_loop_iteration: 0
baseline_commit: 'NO_VCS'
context:
  - '{project-root}/_bmad-output/planning-artifacts/architecture/architecture-itops-2026-10-30/architecture.md'
  - '{project-root}/_bmad-output/planning-artifacts/research/technical-itops-spa-entra-sso-cloudfront-2026-11-07/research.md'
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** The UI sends a fixed `X-User-Id: itops-ui`, and the API trusts whatever that header says. Entra sign-in (AD-12) and token verification (AD-13) are designed but not built, and no Entra app registrations exist yet.

**Approach:** Build both halves per AD-12/AD-13, plus a bypass flag so the app keeps working locally until the registrations exist. API: `ITOPS_AUTH_MODE=entra|disabled`. UI: `config.json` `authEnabled: false`. The bypass is accepted only when `ITOPS_ENV=local`.

## Boundaries & Constraints

**Always:**
- **API, `src/itops_agent/api/auth.py`:** the only reader of `Authorization`. It uses PyJWT[crypto] ≥2.14 with one cached `PyJWKClient(https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys)`; key fetches run in the threadpool. Required:
  - alg `RS256` only; `ver == "2.0"`
  - `aud == ITOPS_AUTH_AUDIENCE` (the GUID); `iss == https://login.microsoftonline.com/{tenant}/v2.0`; `tid == ITOPS_AUTH_TENANT_ID`
  - `azp ∈ ITOPS_AUTH_ALLOWED_CLIENTS`; `oid` present; `exp`/`nbf` valid with 60 s leeway
  - `ITOPS_AUTH_SCOPE` (default `access_as_user`) an exact element of `scp.split()`
  - `ITOPS_AUTH_ROLE` (default `ITOps.User`) an exact element of `roles`

  It returns `UserContext(user_id=oid, roles=[...])`. Missing or invalid token → 401 `{"error":{"code":"unauthenticated","message","request_id"}}` with `WWW-Authenticate: Bearer`. Scope, role or client failure → 403 `forbidden`.
- **Coverage:** every `/v1/*` route depends on auth. `/healthz` stays open and returns `{"status":"ok"}`, plus the version only in `local`. `X-User-Id` is no longer read. The server generates `request_id`, ignores any client `X-Request-Id`, and returns it in an `X-Request-Id` response header.
- **Environment guard:** `ITOPS_ENV` is `local|dev|prod`, default `prod`. `ITOPS_AUTH_MODE` defaults to `entra`. `disabled` with any env other than `local` makes app startup fail with a clear error. `disabled` + `local` yields `UserContext(user_id="dev")` and logs a startup warning. In `local` the server binds 127.0.0.1, and `/docs` and `/openapi.json` are served only in `local`. In `entra` mode, startup fails if the tenant, audience or allowed clients are unset.
- **UI:** it reads `/config.json` before rendering, with keys `authEnabled`, `tenantId`, `spaClientId`, `apiScope` (full `api://<apiAppId>/access_as_user`) and `sourceHosts`. If it can't be loaded, show a "Configuration missing" screen. In dev, Vite serves `ui/config.dev.json` at `/config.json` (`authEnabled: false`); `config.json` is never part of the build.
  - **`authEnabled: false`:** no MSAL code runs and no `Authorization` header is sent; a small "Local mode – sign-in off" badge is shown.
  - **`authEnabled: true`:** MSAL React 5 / msal-browser 5, one `PublicClientApplication`, `await initialize()`, authority `https://login.microsoftonline.com/{tenantId}`, `loginRedirect` only, sessionStorage cache. `redirectUri` and `postLogoutRedirectUri` = `<origin>/redirect.html`, a second Vite entry that calls `broadcastResponseToMainFrame()` and never loads MsalProvider.
  - **Tokens:** only `ui/src/api.ts` attaches them, via `acquireTokenSilent({scopes:[apiScope]})`. On `InteractionRequiredAuthError`, or `BrowserAuthError` with code `timed_out`/`monitor_window_timeout`, call `acquireTokenRedirect`.
  - **API 401:** retry once with `forceRefresh`, then redirect at most once per tab session (sessionStorage flag), then show the "Sign-in failed" screen.
  - **API 403 or `AADSTS50105`:** show the "No access" screen naming the ITOps Users group.
  - **Header:** shows the signed-in user's name and "Sign out" (`logoutRedirect` after clearing the app's history key).
- **Errors:** the UI parses both `{"error":{message}}` and the old `{"detail"}` shapes.
- **Tests:** offline. Locally generated RSA keys, signed test tokens and a fake JWKS (no network).

**Never:**
- Out of scope: CloudFront/S3/CDK, NDJSON streaming, rate limits, the AD-18 rendering allow-list, moving history to sessionStorage, popups.
- Don't put secrets in config.json.
- The bypass never works outside `ITOPS_ENV=local`.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|---|---|---|---|
| Valid token | all claims correct | 200; trace/audit `user_id` = oid | N/A |
| No/garbage token | no header, malformed, bad signature, wrong alg (HS256/none) | 401 + `WWW-Authenticate: Bearer` | envelope `unauthenticated` |
| Wrong aud/iss/tid/ver, expired | each individually | 401 | envelope |
| Wrong azp, missing scope, missing role | each individually | 403 | envelope `forbidden` |
| Unknown kid | key not in JWKS | one refetch (PyJWKClient), then 401 | logged |
| Bypass local | `ITOPS_ENV=local`, `AUTH_MODE=disabled` | requests succeed as `dev`; startup warning | N/A |
| Bypass outside local | `disabled` + `dev`/`prod`/unset env | app fails to start | clear message |
| Entra misconfigured | `entra` + missing tenant/audience/clients | app fails to start | clear message |
| Client X-Request-Id | header sent | ignored; server id in the response header | N/A |
| UI auth off | config `authEnabled:false` | no MSAL, no Authorization header, badge shown | N/A |
| UI 401 twice | token rejected after forceRefresh and one redirect | "Sign-in failed" screen | no loop |
| UI 403 | API forbidden | "No access" screen | no redirect |

</frozen-after-approval>

## Code Map

- `pyproject.toml` / `uv.lock` -- add `PyJWT[crypto]>=2.14` (`uv add`).
- `src/itops_agent/config.py` -- add `env`, `auth_mode`, `auth_tenant_id`, `auth_audience`, `auth_allowed_clients: list[str]`, `auth_scope="access_as_user"`, `auth_role="ITOps.User"`, with a startup validation helper.
- `src/itops_agent/models.py` -- `UserContext` gains `roles: list[str] = []`. Keep the `user_id` default for the CLI and eval.
- `src/itops_agent/api/auth.py` (new) -- `AuthError` (401/403 + code), `verify_token(token, settings) -> UserContext`, the FastAPI dependency `current_user`, and `validate_auth_settings(settings)`.
- `src/itops_agent/api/app.py` --
  - Replace `current_user` with `auth.current_user`.
  - Add a request-id middleware: generate the id, store it on `request.state`, set the response header.
  - Add an `AuthError` exception handler that writes the envelope.
  - Run `validate_auth_settings` at startup.
  - Serve `/docs` only in local and slim down `/healthz`.
  - `ask` uses `request.state.request_id`.
- `src/itops_agent/api/server.py` -- bind host `127.0.0.1` when `env == "local"`, else `0.0.0.0`.
- `tests/test_auth.py` (new) -- the matrix rows above: an RSA key pair from `cryptography`, a monkeypatched `PyJWKClient`/signing-key lookup, and TestClient tests for 401/403/200, the request-id header, the startup guards and `/healthz`.
- `tests/test_orchestrator.py` -- the existing API test overrides `auth.current_user` (or runs in local+disabled); its expectations stay unchanged.
- `ui/package.json` -- add `@azure/msal-browser@^5.29`, `@azure/msal-react@^5.8` (npm install).
- `ui/vite.config.ts` -- add `rollupOptions.input` {main: index.html, redirect: redirect.html}, plus a dev-only middleware serving `ui/config.dev.json` at `/config.json`.
- `ui/redirect.html` + `ui/src/redirect.ts` (new) -- the bridge.
- `ui/config.dev.json` (new) -- `authEnabled:false`, empty IDs, `sourceHosts: []`.
- `ui/src/config.ts` (new) -- load and validate config.
- `ui/src/auth/` (new) -- the MSAL instance, `getToken()`, `signOut()`, the error classification, and an `AuthGate` component (signing-in / failed / no-access / config-missing screens).
- `ui/src/main.tsx` -- load config, then render `AuthGate` → `App`. Wrap in `MsalProvider` only when auth is enabled.
- `ui/src/api.ts` -- drop `X-User-Id`. Attach the bearer token through `getToken()` when auth is enabled. Add 401/403 handling and envelope parsing.
- `ui/src/App.tsx` -- add the header user name, Sign out and the local-mode badge.
- `.env` (local, git-ignored) -- add `ITOPS_ENV=local` and `ITOPS_AUTH_MODE=disabled` so local runs keep working. `.env.example` and `README.md` -- document the auth settings and the bypass rule, plus a short Entra registration note pointing to AD-13.

## Tasks & Acceptance

**Execution:**
- [x] `pyproject.toml`, `src/itops_agent/config.py`, `src/itops_agent/models.py` -- dependency and settings.
- [x] `src/itops_agent/api/auth.py`, `src/itops_agent/api/app.py`, `src/itops_agent/api/server.py` -- verification, guards, request id, envelope.
- [x] `tests/test_auth.py`, `tests/test_orchestrator.py` -- every matrix row; the existing API test keeps passing.
- [x] `ui/` -- packages, bridge, config loading, auth module and screens, api.ts, App header.
- [x] `.env`, `.env.example`, `README.md` -- settings and the bypass rule.

**Acceptance Criteria:**
- Given local `.env` with auth disabled, when the API and the Vite dev server run, then asking a question works exactly as before (no sign-in) and the UI shows the local-mode badge.
- Given `ui/`, when `npm run build` runs, then it succeeds and `dist/` contains `index.html` and `redirect.html` but no `config.json`.

## Implementation Notes

- The startup guard runs in two places: the FastAPI lifespan (`create_app`) and `itops-api` before uvicorn starts (clean exit message). `current_user` also refuses `disabled` outside `local` per request.
- `ITOPS_AUTH_ALLOWED_CLIENTS` accepts a JSON list or comma-separated ids.
- The UI loads MSAL only via dynamic import when `authEnabled: true`; `ui/src/auth/session.ts` is the MSAL-free bridge that `api.ts` and `App.tsx` use.
- "Try again" on the Sign-in failed screen clears the per-tab redirect flag (a user action, not a loop).
- `test_orchestrator.py::test_api_endpoints` now asserts the server-generated request id instead of the client's `req-1` (required by the X-Request-Id rule).

## Spec Change Log

## Review Triage Log

| # | Source | Finding | Verdict | Evidence | Route |
|---|---|---|---|---|---|
| 1 | blind/edge | JWKS endpoint outage or slowness → 401 → UI sign-in recovery; PyJWKClient default 30 s timeout | medium | auth.py:69 has no timeout; :87 maps every `PyJWKClientError`, including connection errors, to 401. | patch |
| 2 | blind | Every 403 shown as "not in ITOps Users group" | medium | api.ts maps every 403 to no-access; server reasons (azp/scope/role) look identical. Spec keeps code `forbidden`, so the fix is a reason-specific message shown on the screen. | patch |
| 3 | blind/edge | No-access "sign in with a different account" passes a no-op: history and the redirect flag survive | medium | screens.tsx:58 `signOut(() => {})`; the spec requires sign-out to clear the history key. | patch |
| 4 | edge | `redirect()` swallows every BrowserAuthError, not only interaction_in_progress, so the question is silently dropped | medium | msal.ts redirect catch; caller throws AuthInterrupted with no screen. | patch |
| 5 | edge | MSAL chunk import / PublicClientApplication construction failure → unhandled rejection, blank page | low | main.tsx has no try around the import/boot; the fix is a direct try/catch. | patch |
| 6 | edge/blind | Placeholder (all-zero) GUIDs, whitespace or empty scope/role pass startup validation | low | `auth_config_problems` only checks non-empty; .env.example ships zero GUIDs. Direct validation fix. | patch |
| 7 | edge | `create_app(settings)` validates the given settings but dependencies use `get_settings()` | low | app.py:79-80; current_user and healthz depend on `get_settings`. A one-line dependency override fixes it. | patch |
| 8 | vgap | server.main host binding and startup refusal untested | medium | Pre-verified: no test imports server.main. | patch |
| 9 | vgap | UI parseConfig untested | medium | Pre-verified. | patch |
| 10 | vgap | msal.ts loop guard, no-access and interaction detection untested | medium | Pre-verified. | patch |
| 11 | vgap | sendFeedback auth path untested | low | Pre-verified. | patch |
| 12 | vgap | UI tests not in any documented check command | low | README/project-context list only pytest. | patch |
| 13 | blind/vgap/edge | Docs (LLD, project-context) still describe X-User-Id and client X-Request-Id; README claims every error uses the envelope | low | docs/low-level-design.md:91,132-136,648,702; project-context.md:17. | patch |
| 14 | blind | No production config.json example or hosting contract | low | Only config.dev.json exists. Add `ui/config.example.json` and a README note. | patch |
| 15 | edge | `vite preview` serves no /config.json | low | The plugin has apply 'serve' only. Add `configurePreviewServer`. | patch |
| 16 | edge | test_auth reads ITOPS_* from the developer's shell | low | `_env_file=None` still reads os.environ. Add an autouse delenv fixture. | patch |
| 17 | edge | signOut rejection unhandled after history is cleared | low | App.tsx:47 `void provider.signOut`. Add a direct `.catch` that sets failed status. | patch |
| 18 | blind | Redirect flag never cleared after a successful sign-in | low | "At most once per tab session" is the spec's literal rule. A later 401 with a valid token is rare (expiry goes through getToken's interaction path). Try again resets it. Clearing on signOut is covered by #3. | reject |
| 19 | blind/edge | Envelope only for auth errors; 500s lack X-Request-Id | low | The spec puts the error-envelope refactor beyond auth errors out of scope. The README wording is fixed under #13. | reject |
| 20 | blind/edge | History is shared across accounts that switch without signing out | maybe-false | Needs an account-switch-without-signout flow to confirm; moving history out of localStorage was out of scope. Would be medium. | defer |
| 21 | blind/edge | UI apiScope regex hard-codes access_as_user | false | The spec defines apiScope as the full `api://<apiAppId>/access_as_user`. | reject |
| 22 | blind | sourceHosts parsed but unused | false | A spec-mandated config key, reserved for AD-18 link allow-listing. | reject |
| 23 | blind/vgap/edge | HOST env override removed | false | The spec mandates 127.0.0.1 in local and 0.0.0.0 otherwise; an override would undo the local-only bypass guarantee. The LLD mention is fixed under #13. | reject |
| 24 | blind | Feedback not tied to the requester's own request_id | low | Not part of the auth intent; adding ownership checks needs a request store. | reject |
| 25 | edge | Repeated silent interaction redirects every ask | maybe-false | After a redirect MSAL caches the access token, so silent calls succeed until expiry; would only be low. | reject |
| 26 | edge | Blocked sessionStorage makes isLoginPending miss the return-without-account case | low | Rare on corporate browsers; the fix adds an in-memory fallback. | reject |
| 27 | edge | UI accepts authEnabled:false in any environment | false | The UI cannot know the server env; the API enforces the guard and its 401 shows an explicit "sign-in is off in config.json" error. | reject |

## Verification

**Commands:**
- `uv run pytest -q` -- expected: all pass.
- `uv run ruff check src tests eval` -- expected: clean.
- `cd ui && npm run build` -- expected: typecheck and build succeed, with redirect.html in dist.
