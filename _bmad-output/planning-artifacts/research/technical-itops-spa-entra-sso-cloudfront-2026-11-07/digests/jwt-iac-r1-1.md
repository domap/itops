# Digest jwt-iac-r1-1: FastAPI Entra token validation library + IaC (CDK vs Terraform)
Researcher run 2026-11-07. All claims trace to sources retrieved this run. Accessed date for every row: 2026-11-07.

## Dimension 3: FastAPI token validation library

### Findings
| # | Claim | Source | Publisher | Pub date | Conf | Class |
|---|---|---|---|---|---|---|
| 1 | PyJWT latest is 2.15.1 (Sep 28 2026). Earlier releases: 2.15.0 (Sep 23 2026), 2.14.0 (Sep 11 2026), 2.13.0 (May 2026), 2.12.0/2.12.1 (Mar 2026). That is about 5 releases in 2026, so it is actively maintained. | https://pypi.org/project/PyJWT/#history | PyPI | 2026-09-28 | high | version/maintenance |
| 2 | In PyJWT, `PyJWKClient` caches the JWK set by default (`cache_jwk_set=True`, `lifespan=300`s). Its per-kid LRU cache is off by default (`cache_keys=False`, `max_cached_keys=16`). A kid miss triggers one refetch (`get_signing_keys(refresh=True)`), with a 30s cooldown since the last successful fetch. A failed refresh does not wipe the cached set. Default timeout is 30s. | https://raw.githubusercontent.com/jpadilla/pyjwt/master/jwt/jwks_client.py | GitHub jpadilla/pyjwt (master) | undated (master) | high | pattern |
| 3 | `PyJWKClient` fetches synchronously with `urllib.request`. In async FastAPI handlers, call it through `run_in_threadpool`/a sync dependency or pre-warm it, otherwise a cache miss blocks the event loop. | same as #2 | GitHub | undated | high (sync is a fact; the mitigation is inference) | pattern |
| 4 | CVE-2026-32597 (CVSS 7.5): PyJWT ignored the `crit` header, so it accepted unknown critical extensions. Affects all versions before 2.12.0. | https://advisories.gitlab.com/pypi/pyjwt/CVE-2026-32597/ | GitLab Advisory DB | 2026 | medium (only the search summary was read) | security |
| 5 | CVE-2026-102269 (CVSS 4.8): PyJWT 2.13.0 accepted non-Base64URL characters in the signature segment, so revocation keyed on the raw token string can be bypassed. Fixed in 2.14.0. **Pin PyJWT>=2.14.0 (2.15.1 is the latest).** | https://advisories.gitlab.com/pypi/pyjwt/CVE-2026-102269/ | GitLab Advisory DB | 2026 | medium (only the search summary was read) | security |
| 6 | fastapi-azure-auth (Intility) latest is 5.3.0 (Jul 2 2026). Earlier: 5.2.1 (Jul 2 2026), 5.2.0 (Jul 2025), 5.1.x (early 2025). Releases come every few months, so it is maintained at a moderate pace. | https://pypi.org/project/fastapi-azure-auth/#history | PyPI | 2026-07-02 | high | version/maintenance |
| 7 | fastapi-azure-auth provides `SingleTenantAzureAuthorizationCodeBearer(app_client_id, tenant_id, scopes=...)`, scope enforcement via `Security(azure_scheme, scopes=[...])`, multi-tenant and B2C classes, a Swagger UI Authorize button with PKCE, and async config loading (`await azure_scheme.openid_config.load_config()`). | https://pypi.org/project/fastapi-azure-auth/ | PyPI | 2026-07-02 | high | pattern |
| 8 | fastapi-azure-auth uses PyJWT internally (`jwt.PyJWK(key,'RS256')`). It loads the v2.0 OIDC metadata (`/{tenant}/v2.0/.well-known/openid-configuration`), takes the issuer from discovery, fetches with an async HTTP client (10s timeout), and caches the config and keys for 24h behind a refresh lock. `openid_config.py` contains no kid-miss refetch. Handling elsewhere in the package was not verified. | https://raw.githubusercontent.com/intility/fastapi-azure-auth/main/fastapi_azure_auth/openid_config.py | GitHub intility | undated (main) | medium. The fetch summary named the HTTP import as `httpx2`, which may be a summarizer artifact for `httpx`; the kid-miss behaviour needs a check of `auth.py`. | pattern |
| 9 | python-jose latest is 3.5.0 (May 28 2025), with no release for about 17 months. Before 3.4.0 (Feb 2025) it had a gap of about 3.7 years (3.3.0, Jun 2021). | https://pypi.org/project/python-jose/#history | PyPI | 2025-05-28 | high | maintenance |
| 10 | python-jose is widely described as abandoned. The FastAPI full-stack template discussion asks about migrating to authlib or others, and Okta removed it from okta-jwt-verifier over its CVEs. Its CVEs include CVE-2024-33663 (algorithm confusion, versions up to 3.3.0), CVE-2024-33664 (JWE decompression DoS) and CVE-2025-61152 (alg=none when verify is disabled). | https://github.com/tiangolo/full-stack-fastapi-template/discussions/1188 ; https://devforum.okta.com/t/vulnerability-in-okta-jwt-verifier-dependency-python-jose/29596 ; https://tracker.debian.org/python-jose | GitHub / Okta forum / Debian | various, 2024–2025 | medium-high (2+ independent sources) | maintenance/security |
| 11 | A single source (Debian tracker) lists CVE-2026-85394: python-jose up to 3.5.0 has an incomplete fix for CVE-2024-33663. **Unverified, single source.** | https://security-tracker.debian.org/tracker/CVE-2026-85394 | Debian | 2026 | low | security |
| 12 | joserfc (Authlib's successor JOSE library) latest is 1.8.0 (Nov 3 2026), with frequent releases (1.7.3 to 1.8.0 between Jul and Nov 2026). It is very active but provides only JOSE primitives: it has no built-in Entra/JWKS-fetching client (inferred from its scope, not verified this run). | https://pypi.org/project/joserfc/#history | PyPI | 2026-11-03 | high (version) / low (feature scope) | version/maintenance |
| 13 | MSAL Python acquires tokens and does not validate them. A maintainer said "We do not currently support that" for API token validation. Community answers point to PyJWT or fastapi-azure-auth. | https://github.com/AzureAD/microsoft-authentication-library-for-python/issues/274 | GitHub AzureAD | undated (older issue) | medium | pattern |
| 14 | Microsoft says web APIs must validate access tokens and accept only tokens whose `aud` matches their application. They must validate the signature and issuer against the OIDC discovery document. For v2 tokens, use the `/{tenant}/v2.0/.well-known/openid-configuration` metadata. For single-tenant, `iss` must exactly match the metadata issuer (`https://login.microsoftonline.com/{tid}/v2.0`). Validate `iss` against the metadata, the `tid` and the signing-key issuer. v2 tokens carry only `kid` (no `x5t`). | https://learn.microsoft.com/en-us/entra/identity-platform/access-tokens | Microsoft Learn | ms.date 2025-05-14, updated 2026-07-17 | high | pattern |
| 15 | Microsoft warns: "you can't validate tokens for Microsoft Graph according to these rules due to their proprietary format". Accepting tokens meant for another resource is the confused-deputy problem (CWE-441). So the SPA must request a token for the API's scope, not a Graph token. | same as #14 | Microsoft Learn | 2026-07-17 | high | pattern/security |
| 16 | Microsoft: Entra rotates signing keys periodically, and apps must handle rotation automatically. It suggests checking for key updates every 24h. Token version is set via the manifest `requestedAccessTokenVersion` (2 gives v2 tokens; null or 1 gives v1). In v2 tokens, `aud` is the API's client-ID GUID (sample token shows a GUID `aud`). **The GUID-vs-api:// detail is inferred from the sample token, not an explicit statement read this run.** | same as #14 | Microsoft Learn | 2026-07-17 | high (rotation, version setting) / medium (aud format) | pattern |
| 17 | Microsoft: validating the token alone isn't enough. The API must check `scp` (delegated, space-separated, e.g. `access_as_user`) and/or `roles` (app roles, for daemon or user-assigned roles). Microsoft.Identity.Web rejects tokens that carry neither, unless ACL mode is enabled. Use separate roles for users and apps. App-only tokens can be detected by `oid == sub`. | https://learn.microsoft.com/en-us/entra/identity-platform/scenario-protected-web-api-verification-scope-app-roles | Microsoft Learn | ms.date 2025-01-30, updated 2026-06-15 | high | pattern |

### Comparison
| Library | Latest (date) | Maintenance | JWKS cache / kid-miss refetch | Entra iss/aud/scp/roles | Async | Known CVEs | Verdict |
|---|---|---|---|---|---|---|---|
| PyJWT + PyJWKClient | 2.15.1 (2026-09-28) | Active (5 releases in 2026) | Yes: 300s set cache plus a single refetch on kid miss (30s cooldown) | iss/aud/exp/nbf built in (`issuer=`, `audience=`). scp/roles/tid are yours to code. | Sync fetch: wrap it in a threadpool | CVE-2026-32597 (<2.12), CVE-2026-102269 (2.13) | **Finalist.** Pin ≥2.14 |
| fastapi-azure-auth | 5.3.0 (2026-07-02) | Moderate | 24h cache. No kid-miss refetch seen in `openid_config.py` | Single-tenant class, v2 issuer from discovery, scopes via `Security()`. Roles: check them yourself (not verified). | Native async | None found (not searched specifically) | **Finalist.** Least code, plus Swagger PKCE |
| Authlib / joserfc | joserfc 1.8.0 (2026-11-03) | Very active | You build it | You build it | n/a | none found | Viable but more DIY than PyJWT |
| python-jose | 3.5.0 (2025-05-28) | Abandoned per 2+ sources | n/a | n/a | n/a | Multiple | **Screen out** |
| msal | n/a | n/a | Does not validate | Does not validate | n/a | n/a | **Screen out** (wrong tool) |

## Dimension 5: IaC, AWS CDK vs Terraform

### Findings
| # | Claim | Source | Publisher | Pub date | Conf | Class |
|---|---|---|---|---|---|---|
| 1 | aws-cdk-lib v2 latest is v2.275.0 (26 Oct 2026). Earlier: v2.274.0 (20 Oct), v2.273.0 (8 Oct), v2.272.0 (30 Sep), v2.271.0 (25 Sep), v2.270.0 (17 Sep). That is a weekly-ish cadence, so it is healthy. Recent releases carry many "breaking" L1 changes (removed `Id` attributes on L1 resources). Pin versions and read the changelogs. | https://github.com/aws/aws-cdk/releases | GitHub aws/aws-cdk | 2026-10-26 | high (year inferred from the cadence and the docs page referencing v2.275.0) | version/maintenance |
| 2 | CDK Python docs confirm `S3BucketOrigin.with_origin_access_control(bucket)` (available since v2.156.0, Sep 2024). It configures OAC, and AWS "strongly" recommends it over legacy OAI. It auto-grants KMS key access for SSE-KMS buckets. | https://docs.aws.amazon.com/cdk/api/v2/python/aws_cdk.aws_cloudfront_origins/S3BucketOrigin.html | AWS docs | page at v2.275.0 | high | pattern |
| 3 | hashicorp/aws provider latest is v6.72.0 (Nov 4 2026), with weekly releases on the v6 major. | https://github.com/hashicorp/terraform-provider-aws/releases | GitHub HashiCorp | 2026-11-04 | high | version |
| 4 | Terraform CLI latest is v1.17.1 (Oct 28 2026), with 1.16.7 maintained in parallel. | https://github.com/hashicorp/terraform/releases | GitHub HashiCorp | 2026-10-28 | high | version |
| 5 | OpenTofu latest is v1.13.9 (5 Nov 2026), with 1.12.12 backported. These are bug fixes, including a local-backend state persistence fix. | https://github.com/opentofu/opentofu/releases | GitHub OpenTofu | 2026-11-05 | high | version |
| 6 | Terraform has been under BSL 1.1 since 2023. Using it to provision your own infrastructure is permitted. IBM closed its HashiCorp acquisition in Feb 2025 ($6.4B), and sources report no license change under IBM. OpenTofu stays MPL 2.0 under Linux Foundation/CNCF (Sandbox, Apr 2025). The two codebases are diverging. | https://spacelift.io/blog/hashicorps-license-change ; https://jorijn.com/en/blog/opentofu-vs-terraform-2026-the-fork-finally-diverged/ ; https://www.cloudmagazin.com/en/2026/03/22/opentofu-vs-terraform-what-the-ibm-acquisition-means-for-your-infrastructure/ | Spacelift / blog / cloudmagazin | 2023–2026 | medium (vendor and blog sources, consistent) | licensing |
| 7 | CDKTF was sunset and archived by HashiCorp on Dec 10–11 2025, citing no product-market fit. A community fork, CDK Terrain (CDKTN), exists and is on the Thoughtworks Radar. CDKTF is not a path for a "Python plus Terraform" route. | https://github.com/hashicorp/terraform-cdk ; https://www.thoughtworks.com/es-es/radar/tools/cdk-terrain | GitHub / Thoughtworks | 2025-12 | high (2+ sources) | maintenance |
| 8 | Practitioner comparisons (2026) agree: CDK fits AWS-only, code-first teams. Because it runs on CloudFormation, it inherits automatic rollback, managed state and drift detection. Terraform wins on multi-cloud reach, hiring and provider breadth, with state management listed as a weakness. These are mostly SEO-style posts with no rigorous 6–12-month retrospectives. | https://dev.to/aws-builders/aws-cdk-vs-terraform-the-complete-2026-comparison-3b4p ; https://www.issoh.co.jp/md/tech/3161 ; https://devopsboys.com/blog/terraform-vs-cdk-vs-cloudformation-2026 | DEV / issoh / devopsboys | 2026 | low-medium | pattern |

### Comparison (for a small Python team, AWS-only, S3+CloudFront(OAC)+Fargate+ALB)
| Criterion | AWS CDK v2 (Python) | Terraform / OpenTofu + hashicorp/aws |
|---|---|---|
| Latest | aws-cdk-lib 2.275.0 (2026-10-26) | TF 1.17.1 (2026-10-28) / Tofu 1.13.9 (2026-11-05); provider 6.72.0 (2026-11-04) |
| Language | Python (same as the backend) | HCL |
| State | Managed by CloudFormation (no backend to run) | You run the S3 backend (locking) |
| Failure handling | CloudFormation auto-rollback | Partial applies need manual cleanup (per issoh) |
| High-level constructs | `S3BucketOrigin.with_origin_access_control` (verified). `ecs_patterns.ApplicationLoadBalancedFargateService` not verified this run. | terraform-aws-modules (not verified this run) |
| Licensing | Apache-2.0 (not verified this run) | Terraform BSL 1.1 (fine for own infra); OpenTofu MPL 2.0 |
| Ecosystem risk | Weekly releases; frequent L1 breaking changes | Healthy; CDKTF dead; TF/Tofu diverging |

Leaning (inference): for this profile, the evidence favours AWS CDK (Python). The team writes Python, targets AWS only, wants no state backend to run, and gets a verified OAC L2 construct.

## Leads worth chasing
- fastapi-azure-auth `auth.py`: does it refetch on a kid miss, and does it expose `roles` for checks? Also check what the `httpx2` import is, and whether the default `aud` is the client-ID GUID or `api://`.
- Confirm the Microsoft statement on v2 `aud` = client ID GUID versus the App ID URI (accessTokenAcceptedVersion/requestedAccessTokenVersion docs, "Validate the audience" section).
- Read the GitLab advisory pages for CVE-2026-102269 and CVE-2026-32597 directly. Check CVE-2026-85394 for python-jose against NVD.
- CDK `ecs_patterns.ApplicationLoadBalancedFargateService` Python docs page; terraform-aws-modules/ecs and cloudfront module versions.
- PyJWT async story: any `PyJWKClient` async variant, or community async wrappers.

## Looked for but could not find
- Rigorous practitioner retrospectives 6–12 months into CDK or Terraform adoption (found only generic comparison posts).
- An explicit Microsoft sentence on v2 `aud` format (GUID vs api:// URI) on the pages read.
- A dedicated CVE search for fastapi-azure-auth (not run; budget).
- An authoritative OpenTofu license statement on its releases page (license sourced from third parties).
