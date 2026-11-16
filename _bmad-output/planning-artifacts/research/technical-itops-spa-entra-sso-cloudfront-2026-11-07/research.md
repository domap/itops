---
title: 'technical research: itops SPA on S3+CloudFront with Entra ID SSO'
type: 'technical'
topic: 'itops SPA on S3+CloudFront with Entra ID SSO'
decision: 'How to ship the itops React UI as an independent SSO-protected web app and how the API verifies callers'
source: 'native run'
status: complete
preset: 'standard'
validation: 'normal'
created: '2026-11-07'
updated: '2026-11-07'
claims_verified: 12
claims_unverified: 4
claims_overturned: 1
---

# Technical research: itops SPA on S3 + CloudFront with Entra ID SSO

**Decision this research serves:** how to ship the itops React UI as an independent, SSO-protected web app, and how the FastAPI backend verifies callers. Fixed inputs: the IdP is Microsoft Entra ID, hosting is S3 + CloudFront, and the API validates the JWT itself.

## Executive summary

**What to do:**

- **Browser sign-in.** Use **MSAL React 5.x** with full-page **redirect** login and the new **redirect bridge page**. Store tokens in the default **sessionStorage**.
- **Entra.** Register **two Entra apps**: an SPA client and an API that exposes `access_as_user`. Request **v2 tokens**, and assign security groups to app roles.
- **API.** In FastAPI, validate tokens with **PyJWT ≥ 2.14 and `PyJWKClient`**. Check signature, `iss`, `aud`, `exp`, `tid`, and then `scp`/`roles`.
- **Hosting.** Host the build in a **private S3 bucket behind CloudFront (OAC)**. Use a CloudFront Function, not custom error responses, for deep links.
- **API routing.** Route **`/api/*` in the same distribution** to an **internal ALB through a CloudFront VPC origin**. This avoids CORS and stops anyone calling the ALB directly.
- **Infrastructure.** Write it in **AWS CDK (Python)**.

**Findings behind these choices:**

1. **CloudFront will wait 120 s at most for a silent response** (default 30 s; more only through a quota request) [33][29][34]. A `/v1/ask` that takes 120–300 s must therefore **stream** (send keep-alive bytes) or run as a **background job**. The timeout applies to the first byte and to every gap between packets, and is not a cap on total duration [34][35].
2. **MSAL React v5 (5.8.1) supports React 19.2.1+ only and requires a redirect bridge page** that must be served without COOP headers and with `no-store` [1][2][3][4]. This changes both the Vite build and the CloudFront header policies.
3. **Entra v2 access tokens carry `aud` = the API's client-ID GUID and `iss` = `https://login.microsoftonline.com/{tid}/v2.0`**, but only when the API registration sets `requestedAccessTokenVersion: 2`. Left null, it defaults to v1 [11][12][14].

**Biggest caveat:** the **streaming design for slow asks is inferred** from AWS's timeout rules [34][35]. No AWS document walks through server-sent events or chunked streaming through CloudFront to an ALB. Prove it with a spike before building the UI on it. The fallback is a background job that the browser polls.

## 1. Browser sign-in with MSAL React

- **Versions.** `@azure/msal-react` 5.8.1 (≈2026-11-06) with `@azure/msal-browser` 5.29.0 [1]. v5 officially supports **React ≥ 19.2.1 only**. There was never a v4; it went from v3 to v5 [2]. The npm peer range still lists React 16–18, but the docs say these are unsupported [1][2]. Pin `react@^19.2.1`.
- **Redirect bridge page (new in v5).** It is a small `redirect.html` that calls `broadcastResponseToMainFrame()`.
  - `redirectUri` must point to it, and the Entra SPA redirect URI must match exactly [3].
  - In Vite it goes in as a second `rollupOptions.input`. Because it is a separate HTML file, it never loads `MsalProvider` (Microsoft's "outside the provider" rule is written for Next.js and Angular) [3].
  - It must be served **without `Cross-Origin-Opener-Policy`**, with `Cache-Control: no-store`, and from your own origin [4].
  - `postLogoutRedirectUri` should also point to a bridge page [4].
- **Other v5 API changes** [4]:
  - Create the client with `new PublicClientApplication()` followed by `await initialize()`.
  - Read tokens from `ACQUIRE_TOKEN_SUCCESS`; `LOGIN_SUCCESS` now carries only account info.
  - Branch on `errorCode`, because `message` is now a generic docs link.
  - The in-progress statuses `Login`, `SsoSilent` and `AcquireToken` are merged into `AcquireToken` [2].
  - *Unverified:* one researcher saw APIs removed in v5 still shown on Microsoft's initialization page. Where the two disagree, trust the migration guide [4].
- **Redirect, not popup.** Microsoft lists full-page redirect first when third-party cookies are blocked. Popups are the fallback, browsers are reducing popup support, and mixing both styles in one app is discouraged [5].
- **Token renewal.**
  - Call `acquireTokenSilent` before every API call. On `InteractionRequiredAuthError`, fall back to `acquireTokenRedirect` [7].
  - Keep a single MSAL instance; concurrent interactive calls fail with `interaction_in_progress` [7].
  - SPA refresh tokens last **24 h**, after which one top-level redirect is needed. It is usually invisible to the user [6][5].
  - Silent renewal through hidden iframes fails more often when third-party cookies are blocked [5].
- **Token storage.** Use **sessionStorage**, the default.
  - `localStorage` is shared across tabs and encrypted, but Microsoft says the encryption limits how long tokens persist; it is not extra security [8].
  - Memory storage **doesn't support the redirect flow** [8].
  - All browser storage is safe only if the app has no XSS [8], so a strict CSP matters (§4).

## 2. Entra app registration and permissions

- **Two registrations** [9][10]:
  - **SPA:** platform "Single-page application", redirect URI = the bridge page. Auth code + PKCE is the only supported flow [5].
  - **API:** Application ID URI `api://<appId>` with scope `access_as_user`. Pre-authorize the SPA's client ID so users get no consent prompt [10][11].
- **Token version.** Set `requestedAccessTokenVersion: 2` on the API registration; null means v1 [11]. In v2 tokens, `aud` = the API's client-ID GUID, `iss` ends in `/{tid}/v2.0`, and `azp` = the SPA's client ID [12].
- **User identity.** Key users on **`oid` + `tid`**, which are immutable and safe to use as a database key [12]. `preferred_username` and `name` change over time and are for display only [12].
- **Permissions.** Define **app roles on the API** (e.g. `ITOps.User`, `ITOps.Admin`) and **assign security groups to them** [9].
  - Roles move with the app, and tokens carry only `roles`, which avoids the problem of the groups claim being dropped above 200 groups [9][12].
  - Group-based assignment needs **Entra ID P1/P2**, and nested groups are not supported [13].
  - Turn on "Assignment required" so only assigned users can sign in [13]. *Which* enterprise app needs it (SPA, API or both) was not confirmed (see Open questions).

## 3. Token validation in FastAPI

- **What Microsoft requires** [14][15]:
  - Accept only tokens whose `aud` is this API.
  - Validate the signature against the v2.0 discovery keys.
  - For single tenant, `iss` must exactly equal `https://login.microsoftonline.com/{tid}/v2.0`.
  - Check `exp`/`nbf` (standard JWT practice; not stated on these pages), then check that `scp` contains `access_as_user` and/or the required `roles`. Reject a token that has neither. This is how Microsoft.Identity.Web behaves, taken here as the rule [15].
  - Keys rotate, so the client must refetch them automatically [14].
  - Never validate a Graph token: its format is proprietary, and accepting another resource's token is the confused-deputy problem [14].
- **Library comparison:**

| Library | Latest | Keys | Fit | Verdict |
|---|---|---|---|---|
| PyJWT + `PyJWKClient` | 2.15.1 (2026-09-28) [16] | 300 s key cache; one refetch on an unknown `kid`, 30 s cooldown; a failed refetch raises an error but doesn't wipe the cache [17] | iss/aud/exp built in; scp/roles take a few lines; the key fetch is **synchronous**, so run it in a threadpool [17] | **Pick.** Pin `>=2.14` (CVE fixes) [18] |
| fastapi-azure-auth | 5.3.0 (2026-07-02) [19] | 24 h cache; no unknown-`kid` refetch seen in its config loader [20] | Least code, async, Swagger PKCE button [19] | Runner-up |
| Authlib / joserfc | 1.8.0 | You build key fetching and claim checks | Low-level building blocks | Not chosen |
| python-jose | 3.5.0 (2025-05) [21] | — | Described as abandoned, with several CVEs [22] | Ruled out |
| msal (Python) | — | Does not validate tokens [23] | Wrong tool | Ruled out |

- **Why PyJWT wins:** it is the only option where re-fetching keys after a rotation is confirmed in the source code [17]. fastapi-azure-auth runs on PyJWT anyway [20], so choosing PyJWT removes a layer. The runner-up would win if the team wants the Swagger "Authorize" button for free and confirms its key handling.

## 4. Hosting: S3 + CloudFront

- **Bucket access: OAC, not OAI.** AWS marks OAI as legacy [24].
  - Bucket policy: `cloudfront.amazonaws.com` may call `s3:GetObject`, conditioned on `AWS:SourceArn` = the distribution ARN.
  - Object ownership must be "bucket owner enforced", the origin must be the REST endpoint (not the website endpoint), and signing must be `always`. SSE-KMS needs a matching key-policy statement [24].
- **Deep links.**
  - Custom error responses (403/404 → `/index.html`) are reported to apply **to the whole distribution**, so they would turn real `/api` 403/404s into a 200 HTML page. Community sources say this; it was not confirmed in AWS docs [25].
  - Use a **viewer-request CloudFront Function on the default (S3) behavior only**: rewrite paths with no file extension to `/index.html` [26].
  - Because the bridge page is a real file (`/redirect.html`), the function leaves it alone.
- **Caching** [27]:
  - Hashed assets: `public, max-age=31536000, immutable`.
  - `index.html` and `redirect.html`: `no-cache` (bridge: `no-store`).
  - Set these as S3 object metadata at upload, and use the managed CachingOptimized policy. With this setup, no invalidations are needed.
- **Security headers.**
  - The managed SecurityHeadersPolicy sets HSTS, nosniff, `X-Frame-Options: SAMEORIGIN` and a referrer policy, but **no CSP** [28]. Use a custom policy with a CSP (1,783-character default limit [29]).
  - MSAL needs `login.microsoftonline.com` in `connect-src` [30] and in `frame-src` for silent iframe renewal [46]. Both are community-sourced; Microsoft publishes no CSP guide for MSAL.js.
  - Do **not** add COOP on `/redirect.html` [4].
  - Entra's own October 2026 CSP rollout affects Microsoft's sign-in pages, not this app [45].
- **API routing.**
  - Put `/api/*` in **the same distribution**. Same origin means no CORS; the managed CORS policies default to `*` anyway [28].
  - Use a **VPC origin to an internal ALB in private subnets**. CloudFront becomes the only way in, with no secret header to rotate [31][32].
  - Limits: 25 VPC origins per account [33]; no Lambda@Edge origin triggers [31].
  - The fallback, if VPC origins can't be used, is an internet-facing ALB with a secret header and the CloudFront prefix list [32].
- **Timeouts (load-bearing).**
  - CloudFront origin response timeout: **default 30 s, 1–120 s, more by quota request** [33][29][34]. CDK docs confirm the default quota allows up to **120 s**; higher values fail at deploy time without an approved increase [36].
  - The timeout counts the wait for the first byte **and every gap between packets**. POST requests are not retried [34].
  - The optional *response completion timeout* (added July 2025) caps total duration only if set [35].
  - ALB idle timeout: 60 s default, 1–4000 s [37].
- **WAF (optional).** $5 per web ACL per month, $1 per rule per month and $0.60 per million requests [38]. An IP allow-list for corporate egress IPs would cost roughly $10–15 a month (an estimate from those rates).

## 5. Infrastructure as code: CDK vs Terraform

| | AWS CDK v2 (Python) | Terraform / OpenTofu |
|---|---|---|
| Health | aws-cdk-lib 2.275.0, about weekly releases; frequent breaking changes to low-level resources, so pin versions [39] | TF 1.17.1 / Tofu 1.13.9, aws provider 6.72.0 [44] |
| Fit | Same language as the backend; `S3BucketOrigin.with_origin_access_control` confirmed [40] | HCL; needs a state backend you run yourself [43] |
| Risk | CloudFormation rolls back failed deploys [43] | BSL licence, though fine for your own infrastructure; Terraform and OpenTofu are diverging [42]; **CDKTF archived Dec 2025** [41] |

**Pick: CDK (Python).** The team is Python, the target is AWS only, there's no state backend to run, and the needed CloudFront construct is confirmed. The evidence from practitioners is mostly opinion posts (low–medium confidence) [43]. Terraform would win if the organisation already runs Terraform for its other infrastructure.

## Cross-dimension insights

- **The redirect bridge page connects sign-in, hosting and the Entra setup.** It is a second Vite entry (§1), the redirect URI in Entra (§2), a path the deep-link function must leave alone, and a path with its own no-COOP, no-store header policy (§4). If any one is wrong, sign-in fails with `redirect_uri_mismatch` or a blank page.
- **The timeout limit forces an API change, not just an infrastructure setting.** Raising CloudFront's limit tops out at 120 s without an AWS ticket (§4), so `/v1/ask` has to stream or become a background job. Streaming also lets the UI show the agent's steps live. `EventSource` cannot send an `Authorization` header, so the SPA must read the stream with `fetch`, using the token from §1.
- **A strict CSP is what makes sessionStorage tokens acceptable.** Microsoft's guidance makes browser storage safe only without XSS (§1), so the CSP in §4 is part of the security model, not a nice-to-have.

## Recommendations

| # | Recommendation | Feeds | Confidence basis |
|---|---|---|---|
| R1 | MSAL React 5.x with redirect login, a bridge page, sessionStorage, and silent-then-redirect token renewal | Architecture (frontend auth decision), UI stories | High: Microsoft docs plus npm [1]–[8] |
| R2 | Two Entra registrations, v2 tokens, an `access_as_user` scope, app roles `ITOps.User`/`ITOps.Admin` assigned to groups, "Assignment required" | Architecture, deployment runbook | High; which app needs "Assignment required" is open [9]–[13] |
| R3 | Replace `X-User-Id` with a PyJWT ≥2.14 bearer-token check (iss, aud, exp, tid, scp/roles); user = `oid`+`tid` | Architecture (retires "trusted gateway"), API story, PRD addendum | High [14]–[18] |
| R4 | S3 (private, OAC) + CloudFront with a deep-link CloudFront Function, a custom security-headers policy with CSP, tiered caching | Architecture (deployment), IaC story | High for OAC and caching; medium for CSP directives (community sources) [24]–[30] |
| R5 | `/api/*` in the same distribution through a VPC origin to an internal ALB | Architecture, IaC story | High [31][32] |
| R6 | Change `/v1/ask` to stream progress plus the final answer, with keep-alive under 30 s, and keep the plain JSON endpoint for the CLI. Spike it first; fall back to a background job with polling | Architecture (new decision), API + UI stories | Medium: inferred from timeout rules [34][35], not a documented recipe |
| R7 | AWS CDK (Python) under `infra/cdk/` | Architecture, IaC story | Medium: health and constructs are high-confidence, practitioner comparisons low [39]–[43] |

## Open questions

- **Which enterprise app needs "Assignment required"?** Read Microsoft's "requiring user assignment" page, then test in the tenant.
- **Is a CloudFront response timeout over 120 s available in the target account?** Check Service Quotas `L-AECE9FA7`. This matters only if R6's streaming spike fails.
- **Does streaming work end to end?** Spike it through CloudFront with a VPC origin and the ALB, checking whether compression buffers the stream and how HTTP/2 behaves.
- **What is the exact `/api/*` origin request policy?** AllViewerExceptHostHeader versus forwarding Host and Authorization was not confirmed in AWS docs. Settle it in the spike.
- **Does `fastapi-azure-auth` re-fetch keys after rotation?** This matters only if the runner-up is reconsidered.

## Source appendix

| # | Supports | Publisher | Pub date | Accessed | Confidence |
|---|---|---|---|---|---|
| [1] | msal-react 5.8.1 / msal-browser 5.29.0, peer range | [npm registry](https://registry.npmjs.org/@azure/msal-react/latest) | ~2026-11-06 | 2026-11-07 | high |
| [2] | v5 supports React ≥19.2.1 only; no v4; status merge | [Microsoft Learn](https://learn.microsoft.com/en-us/entra/msal/javascript/react/migration-guide-v4-v5) | 2026-10-23 | 2026-11-07 | high |
| [3] | Redirect bridge page, Vite input, outside MsalProvider | [Microsoft Learn](https://learn.microsoft.com/en-us/entra/msal/javascript/browser/redirect-bridge) | 2026-10-23 | 2026-11-07 | high |
| [4] | v5 breaking changes; bridge no COOP / no-store; logout bridge | [Microsoft (GitHub)](https://github.com/AzureAD/microsoft-authentication-library-for-js/blob/dev/lib/msal-browser/docs/v4-migration.md) | undated | 2026-11-07 | high |
| [5] | Redirect preferred over popup; third-party cookie effects; spa redirect type | [Microsoft Learn](https://learn.microsoft.com/en-us/entra/identity-platform/reference-third-party-cookies-spas) | 2026-06-15 | 2026-11-07 | high |
| [6] | SPA refresh tokens last 24 h | [Microsoft Learn](https://learn.microsoft.com/en-us/entra/identity-platform/refresh-tokens) | 2026-06-15 | 2026-11-07 | high |
| [7] | acquireTokenSilent pattern, single instance | [Microsoft Learn](https://learn.microsoft.com/en-us/entra/msal/javascript/browser/acquire-token) | 2026-10-23 | 2026-11-07 | high |
| [8] | Cache locations, localStorage encryption caveat, XSS framing | [Microsoft Learn](https://learn.microsoft.com/en-us/entra/msal/javascript/browser/caching) | 2026-10-23 | 2026-11-07 | high |
| [9] | Two registrations; app roles on API; groups → roles | [Microsoft Learn](https://learn.microsoft.com/en-us/entra/identity-platform/howto-add-app-roles-in-apps) | 2026-09-25 | 2026-11-07 | high |
| [10] | Expose API, `api://<appId>`, scope, pre-authorize | [Microsoft Learn](https://learn.microsoft.com/en-us/entra/identity-platform/quickstart-configure-app-expose-web-apis) | 2026-06-15 | 2026-11-07 | high |
| [11] | `requestedAccessTokenVersion` (null → v1), preAuthorizedApplications | [Microsoft Learn](https://learn.microsoft.com/en-us/entra/identity-platform/reference-microsoft-graph-app-manifest) | 2026-09-25 | 2026-11-07 | high |
| [12] | v2 claims: aud GUID, iss /v2.0, oid/tid, scp/roles, group overage | [Microsoft Learn](https://learn.microsoft.com/en-us/entra/identity-platform/access-token-claims-reference) | 2026-07-24 | 2026-11-07 | high |
| [13] | Assignment via Enterprise apps; P1/P2; no nested groups | [Microsoft Learn](https://learn.microsoft.com/en-us/entra/identity/enterprise-apps/assign-user-or-group-access-portal) | 2026-10-06 | 2026-11-07 | high |
| [14] | API token validation rules, key rotation, Graph-token warning | [Microsoft Learn](https://learn.microsoft.com/en-us/entra/identity-platform/access-tokens) | 2026-07-17 | 2026-11-07 | high |
| [15] | Check scp/roles; reject tokens with neither | [Microsoft Learn](https://learn.microsoft.com/en-us/entra/identity-platform/scenario-protected-web-api-verification-scope-app-roles) | 2026-06-15 | 2026-11-07 | high |
| [16] | PyJWT 2.15.1, release cadence | [PyPI](https://pypi.org/project/PyJWT/#history) | 2026-09-28 | 2026-11-07 | high |
| [17] | PyJWKClient caching, unknown-kid refetch, sync fetch | [GitHub jpadilla/pyjwt](https://raw.githubusercontent.com/jpadilla/pyjwt/master/jwt/jwks_client.py) | undated | 2026-11-07 | high |
| [18] | PyJWT CVEs; pin ≥2.14 | [GitLab Advisory DB](https://advisories.gitlab.com/pypi/pyjwt/CVE-2026-102269/) | 2026 | 2026-11-07 | medium |
| [19] | fastapi-azure-auth 5.3.0 features | [PyPI](https://pypi.org/project/fastapi-azure-auth/) | 2026-07-02 | 2026-11-07 | high |
| [20] | fastapi-azure-auth uses PyJWT; 24 h cache; no kid-miss refetch seen | [GitHub intility](https://raw.githubusercontent.com/intility/fastapi-azure-auth/main/fastapi_azure_auth/openid_config.py) | undated | 2026-11-07 | medium |
| [21] | python-jose last release 3.5.0 | [PyPI](https://pypi.org/project/python-jose/#history) | 2025-05-28 | 2026-11-07 | high |
| [22] | python-jose described as abandoned | [GitHub fastapi template](https://github.com/tiangolo/full-stack-fastapi-template/discussions/1188) | 2024–2025 | 2026-11-07 | medium |
| [23] | msal-python doesn't validate tokens | [GitHub AzureAD](https://github.com/AzureAD/microsoft-authentication-library-for-python/issues/274) | undated | 2026-11-07 | medium |
| [24] | OAC over OAI; bucket and KMS policy; object ownership; REST endpoint | [AWS docs](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-restricting-access-to-s3.html) | undated | 2026-11-07 | high |
| [25] | Custom error responses apply distribution-wide | [AWS re:Post (community)](https://repost.aws/questions/QUZESjYOt2SaOwyySrQPVUdA/simple-spa-api-proxy-setup-with-cloudfront) | undated | 2026-11-07 | medium |
| [26] | Viewer-request CloudFront Function SPA rewrite | [Steve Kinney](https://stevekinney.com/courses/aws/writing-a-cloudfront-function) | undated | 2026-11-07 | medium |
| [27] | Tiered TTL caching via S3 metadata; CachingOptimized | [AWS blog](https://aws.amazon.com/blogs/networking-and-content-delivery/host-single-page-applications-spa-with-tiered-ttls-on-cloudfront-and-s3/) | 2023-05-17 | 2026-11-07 | high |
| [28] | Managed SecurityHeadersPolicy (no CSP); managed CORS policies default `*` | [AWS docs](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/using-managed-response-headers-policies.html) | undated | 2026-11-07 | high |
| [29] | Quotas: CSP 1,783 chars; response timeout quota | [AWS General Reference](https://docs.aws.amazon.com/general/latest/gr/cf_region.html) | undated | 2026-11-07 | high |
| [30] | MSAL needs login.microsoftonline.com in connect-src | [Microsoft MSAL.js GitHub issue](https://github.com/AzureAD/microsoft-authentication-library-for-js/issues/7178) | undated | 2026-11-07 | medium |
| [31] | VPC origins: internal ALB, prerequisites, limits | [AWS docs](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-vpc-origins.html) | undated | 2026-11-07 | high |
| [32] | Restrict ALB access: secret header, prefix list | [AWS docs](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/restrict-access-to-load-balancer.html) | undated | 2026-11-07 | high |
| [33] | Response timeout 1–120 s, default 30 s | [AWS docs](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/cloudfront-limits.html) | undated | 2026-11-07 | high |
| [34] | Timeout covers first byte and gaps between packets; POST not retried | [AWS docs](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/DownloadDistValuesOrigin.html) | undated | 2026-11-07 | high |
| [35] | Response completion timeout (optional, Jul 2025) | [AWS What's New](https://aws.amazon.com/about-aws/whats-new/2025/07/amazon-cloudfront-origin-response-timeout-controls/) | 2025-07 | 2026-11-07 | high |
| [36] | CDK: >60 s needs approved quota | [AWS CDK docs](https://docs.aws.amazon.com/cdk/api/v2/docs/aws-cdk-lib.aws_cloudfront_origins.HttpOriginProps.html) | undated | 2026-11-07 | medium |
| [37] | ALB idle timeout 60 s default, 1–4000 s | [AWS docs](https://docs.aws.amazon.com/elasticloadbalancing/latest/application/edit-load-balancer-attributes.html) | undated | 2026-11-07 | high |
| [38] | WAF pricing | [AWS](https://aws.amazon.com/waf/pricing/) | undated | 2026-11-07 | high |
| [39] | aws-cdk-lib 2.275.0, cadence, L1 breaking changes | [GitHub aws/aws-cdk](https://github.com/aws/aws-cdk/releases) | 2026-10-26 | 2026-11-07 | high |
| [40] | CDK `S3BucketOrigin.with_origin_access_control` | [AWS CDK docs](https://docs.aws.amazon.com/cdk/api/v2/python/aws_cdk.aws_cloudfront_origins/S3BucketOrigin.html) | undated | 2026-11-07 | high |
| [41] | CDKTF archived Dec 2025 | [GitHub hashicorp/terraform-cdk](https://github.com/hashicorp/terraform-cdk) | 2025-12 | 2026-11-07 | high |
| [42] | Terraform BSL; IBM; OpenTofu MPL; divergence | [Spacelift](https://spacelift.io/blog/hashicorps-license-change) | 2023–2026 | 2026-11-07 | medium |
| [43] | CDK vs Terraform practitioner comparison (rollback, state) | [DEV Community](https://dev.to/aws-builders/aws-cdk-vs-terraform-the-complete-2026-comparison-3b4p) | 2026 | 2026-11-07 | low |
| [44] | OpenTofu 1.13.9 / Terraform 1.17.1 / provider 6.72.0 | [GitHub opentofu](https://github.com/opentofu/opentofu/releases) | 2026-11-05 | 2026-11-07 | high |
| [45] | Entra CSP rollout affects Microsoft's sign-in pages only | [Microsoft Learn](https://learn.microsoft.com/en-us/entra/identity-platform/content-security-policy) | undated | 2026-11-07 | medium |
| [46] | frame-src for MSAL silent iframe renewal | [community PR](https://github.com/kdelacruz94/m365-startpage/pull/6) | undated | 2026-11-07 | low |

## Staleness map

Computed with `recon_kit.py staleness` from the 17 ledger claims. Re-check windows: versions and limits 1 month, security and ecosystem 6 months, patterns 24 months.

| Re-check by | Claims |
|---|---|
| **Overdue by publication date, but confirmed live on 2026-11-07** | msal-react React ≥19.2.1 [2]; SPA refresh token 24 h [6]; CDK OAC construct [40]; CDKTF archived [41] |
| **2026-12-01** | CloudFront timeouts [33][34][36] (the 60 s figure in [36] was corrected to 120 s by the citation check); ALB idle timeout [37] |
| 2027-01 → 2027-03 | v2 token `aud`/`iss` [12]; PyJWT CVE floor [18] |
| 2028-09 → 2028-11 | Patterns: bridge page [3], token version [11], PyJWKClient [17], VPC origins [31], CSP [30], custom errors [25], streaming [R6] |

The four overdue rows are dated by when their sources were published; the sources themselves were confirmed live on 2026-11-07. **Next practical re-check: 2026-12-01**, for MSAL/CDK versions and the CloudFront timeout limits. Re-check those before the build starts if it slips past then. Refresh this report before acting on it after about 2027-05 (two quarters).
