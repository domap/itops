# Digest — Dimension 4: S3 + CloudFront hosting, routing, headers, API and timeouts (cloudfront-r1-1)

Researcher run: 2026-11-07. Every claim below comes from a source retrieved in this run. "undated" means the page shows no publication date; AWS docs pages are living documents.

## 1. S3 origin security (OAC vs OAI)

| Claim | Source | Publisher | Pub date | Accessed | Conf. | Class |
|---|---|---|---|---|---|---|
| AWS **recommends OAC over OAI**. OAC supports all S3 Regions (including opt-in Regions after Dec 2022), SSE-KMS, and dynamic PUT/DELETE requests. OAI is labelled "legacy, not recommended". | https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-restricting-access-to-s3.html | AWS docs | undated | 2026-11-07 | high | security |
| Bucket policy shape: `Principal: {"Service":"cloudfront.amazonaws.com"}`, `Action: s3:GetObject`, `Resource: arn:aws:s3:::bucket/*`, `Condition: StringEquals AWS:SourceArn = arn:aws:cloudfront::<acct>:distribution/<id>`. | same | AWS docs | undated | 2026-11-07 | high | security |
| SSE-KMS with OAC needs a **KMS key policy statement** for the `cloudfront.amazonaws.com` principal (kms:Decrypt, kms:Encrypt, kms:GenerateDataKey*) with the same `AWS:SourceArn` condition. AWS-managed `aws/s3` keys can't be used this way: that last part is an inference (you can't edit an AWS-managed key's policy) and was not stated on the page. | same | AWS docs | undated | 2026-11-07 | high (inference: medium) | security |
| OAC requires S3 Object Ownership = **Bucket owner enforced** (the default for new buckets). OAC **cannot be used with an S3 website endpoint**, which must be a custom origin, so use the REST bucket endpoint. | same | AWS docs | undated | 2026-11-07 | high | security |
| Use signing behavior `always` ("Sign requests (recommended)"). CloudFront→S3 is always HTTPS only with that setting. | same | AWS docs | undated | 2026-11-07 | high | security |
| With OAC, the bucket can stay fully private ("files must be publicly readable unless you secure your content … by using a CloudFront origin access control"). This implies Block Public Access stays on. No explicit BPA statement was retrieved. | https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/DownloadDistValuesOrigin.html | AWS docs | undated | 2026-11-07 | medium | security |

## 2. SPA deep-link routing

| Claim | Source | Publisher | Pub date | Accessed | Conf. | Class |
|---|---|---|---|---|---|---|
| The common pattern maps S3 403/404 to `/index.html` with status 200 using CloudFront custom error responses. | https://repost.aws/it/knowledge-center/cloudfront-single-page-application (English page returned 403 to fetch; seen via search summary) | AWS re:Post Knowledge Center | undated | 2026-11-07 | medium | pattern |
| Custom error responses are **distribution-wide**, not per cache behavior, so with an `/api/*` behavior they can turn genuine API 403/404 into `index.html` 200. Community sources say this; the AWS custom-error doc page I retrieved does not mention per-behavior scoping. | https://repost.aws/questions/QUZESjYOt2SaOwyySrQPVUdA/simple-spa-api-proxy-setup-with-cloudfront ; https://andrewlock.net/using-lambda-at-edge-to-handle-angular-client-side-routing-with-s3-and-cloudfront/ ; https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/GeneratingCustomErrorResponses.html | re:Post community / blog / AWS docs | undated | 2026-11-07 | medium | pattern |
| Alternative: a **viewer-request CloudFront Function** on the default (S3) behavior only. It rewrites extensionless paths to `/index.html`, so the origin never errors, API behaviors are untouched, and real 404s for missing assets are kept. One reader notes that viewer-response functions don't run on origin 4xx/5xx, so the rewrite has to happen at viewer request. | https://stevekinney.com/courses/aws/writing-a-cloudfront-function ; https://dev.to/roman_abdulmanov/production-ready-aws-cloudfront-for-spa-2gm3 | community | undated | 2026-11-07 | medium | pattern |
| CloudFront Functions limits: 10 KB max function size, 2 MB memory, 100 functions per account. | https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/cloudfront-limits.html | AWS docs | undated | 2026-11-07 | high | limit |

## 3. Caching

| Claim | Source | Publisher | Pub date | Accessed | Conf. | Class |
|---|---|---|---|---|---|---|
| Set Cache-Control as **S3 object metadata at upload**. Hashed assets: `public,max-age=31536000,immutable`. `index.html`: short TTL (AWS example `public,max-age=60,stale-while-revalidate=2592000`). Use **Managed-CachingOptimized**, which honors origin TTLs without capping them. Header-driven revalidation makes invalidations unnecessary. Don't use plain `aws s3 sync`, because each file type needs its own header. | https://aws.amazon.com/blogs/networking-and-content-delivery/host-single-page-applications-spa-with-tiered-ttls-on-cloudfront-and-s3/ | AWS Networking & Content Delivery blog | 2023-05-17 | 2026-11-07 | high | pattern |
| Stricter variant: `index.html` set to `no-cache, no-store, must-revalidate`, plus a zero-TTL cache policy for that path. | https://aws.amazon.com/blogs/dotnet/host-a-net-blazor-webassembly-app-on-amazon-s3-and-amazon-cloudfront/ (search summary) | AWS .NET blog | undated | 2026-11-07 | medium | pattern |
| A response headers policy changes headers sent to viewers. It does **not** control CloudFront's own edge caching, which comes from the cache policy and origin Cache-Control. | https://repost.aws/questions/QUXETfrRb1SGaZGGlr1uOKzA/why-are-my-files-still-being-requested-after-setting-cache-control-with-cloudfront (search summary) | re:Post community | undated | 2026-11-07 | medium | pattern |
| Invalidation quotas: 150 paths/tags per second; 1 wildcard invalidation per second; 15 active wildcard invalidations; 3,000 files in active non-wildcard invalidations. | https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/cloudfront-limits.html ; https://docs.aws.amazon.com/general/latest/gr/cf_region.html | AWS docs | undated | 2026-11-07 | high | limit |

## 4. Security headers and CSP with MSAL

| Claim | Source | Publisher | Pub date | Accessed | Conf. | Class |
|---|---|---|---|---|---|---|
| Managed **SecurityHeadersPolicy** (ID `67f7725c-6f97-4210-82d7-5512b31e9d03`) sets Referrer-Policy `strict-origin-when-cross-origin`, HSTS `max-age=31536000` (no includeSubDomains/preload), X-Content-Type-Options `nosniff` (overrides origin), X-Frame-Options `SAMEORIGIN`, and X-XSS-Protection `1; mode=block`. It sets **no CSP**, so a custom response headers policy is needed for CSP. | https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/using-managed-response-headers-policies.html | AWS docs | undated | 2026-11-07 | high | security |
| A CSP header value in a response headers policy is capped at **1,783 characters** by default (quota adjustable, L-E9944CCE). There are 20 custom response headers policies per account. | https://docs.aws.amazon.com/general/latest/gr/cf_region.html ; https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/cloudfront-limits.html | AWS docs | undated | 2026-11-07 | high | limit |
| MSAL-browser needs `https://login.microsoftonline.com` in **connect-src**: the token endpoint `/oauth2/v2.0/token` and OpenID discovery are fetched from the browser. CSP blocks of these show up in MSAL GitHub issues. | https://github.com/AzureAD/microsoft-authentication-library-for-js/issues/7178 ; https://github.com/AzureAD/microsoft-authentication-library-for-js/issues/3888 | Microsoft MSAL.js GitHub (issues) | undated | 2026-11-07 | medium | security |
| MSAL **silent renewal uses a hidden iframe** to the authority once the refresh token is unusable, so **frame-src** needs `https://login.microsoftonline.com`. Without it, renewal fails under `default-src 'none'`. | https://github.com/kdelacruz94/m365-startpage/pull/6 (community PR); https://git.cqre.net/cqrenet/aoc/commit/4b060322e7adc1a89a6976760f783d9745a9e382 (community; also adds form-action) | community | undated | 2026-11-07 | medium | security |
| Microsoft's Entra CSP rollout (enforcement from mid-to-late Oct 2026) applies to **Microsoft's sign-in pages**, not to the app's CSP. MSAL flows that call Entra STS APIs are unaffected. | https://learn.microsoft.com/en-us/entra/identity-platform/content-security-policy | Microsoft Learn | undated | 2026-11-07 | medium | security |

## 5. API routing: same distribution vs separate domain; preventing ALB bypass

| Claim | Source | Publisher | Pub date | Accessed | Conf. | Class |
|---|---|---|---|---|---|---|
| **CloudFront VPC origins** let an **internal ALB in private subnets** be the origin, making CloudFront the single entry point. AWS frames this as removing the need for ACLs or other bypass controls. | https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-vpc-origins.html ; https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/restrict-access-to-load-balancer.html | AWS docs | undated | 2026-11-07 | high | security |
| VPC-origin prerequisites: the VPC needs an internet gateway (it isn't used for routing) and a free IP in the private subnet for the service-managed ENI. The ALB SG must allow either the prefix list `com.amazonaws.global.cloudfront.origin-facing` or the service-managed SG `CloudFront-VPCOrigins-Service-SG`; the SG option is more restrictive. Not supported: gRPC and Lambda@Edge origin-request/response triggers. Quotas: 25 VPC origins per account; 50 distributions per VPC origin. | same + https://docs.aws.amazon.com/general/latest/gr/cf_region.html | AWS docs | undated | 2026-11-07 | high | security / limit |
| For an **internet-facing ALB**: CloudFront adds a secret custom origin header, and the ALB listener rule forwards only when that header is present, with a default rule returning fixed 403. Use HTTPS to the origin, rotate the header, and add the **AWS-managed CloudFront prefix list** on the ALB SG for L3/L4 filtering. For HTTPS to the ALB, forward Host (AllViewer policy) or ensure the cert matches the origin domain. | https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/restrict-access-to-load-balancer.html | AWS docs | undated | 2026-11-07 | high | security |
| AWS suggests that APIs needing direct ALB access (bypassing CloudFront) be split from those behind CloudFront, for example with a separate private ALB for the CloudFront path. | same | AWS docs | undated | 2026-11-07 | high | pattern |
| Same-origin `/api/*` avoids CORS. A separate API domain needs CORS. Managed CORS response-headers policies exist (SimpleCORS, CORS-With-Preflight), but they default to `Access-Control-Allow-Origin: *`, so a credentialed or specific-origin setup needs a custom policy or app-level CORS. | https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/using-managed-response-headers-policies.html | AWS docs | undated | 2026-11-07 | high (CORS trade-off framing: medium) | pattern |
| Origin request policy / Authorization forwarding: AWS docs show AllViewer being needed to forward Host for HTTPS to an ALB. The specific AllViewerExceptHostHeader + CachingDisabled + Authorization combination was **not confirmed** in this run. | — | — | — | — | unverified | pattern |

## 6. Timeouts (load-bearing)

| Claim | Source | Publisher | Pub date | Accessed | Conf. | Class |
|---|---|---|---|---|---|---|
| **CloudFront origin response timeout: default 30 s, configurable 1–120 s, adjustable via quota increase** (Service Quotas L-AECE9FA7, "Response timeout per origin", default 120 s). This replaces the older "60 s max" figure in the brief. | https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/cloudfront-limits.html ; https://docs.aws.amazon.com/general/latest/gr/cf_region.html ; https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/DownloadDistValuesOrigin.html | AWS docs (3 pages agree) | undated | 2026-11-07 | high | limit |
| Conflict: CDK `HttpOriginProps` docs say values **above 60 s fail at deploy time unless a quota increase has been approved**. It's unclear whether 61–120 s needs a request or is open by default. Treat >60 s as possibly requiring a ticket and verify in the account's Service Quotas console. | https://docs.aws.amazon.com/cdk/api/v2/docs/aws-cdk-lib.aws_cloudfront_origins.HttpOriginProps.html (search summary) | AWS CDK docs | undated | 2026-11-07 | medium | limit |
| The response timeout applies **both to the first byte and to the gap between packets**. For **POST**, CloudFront does **not retry** after a read timeout. So a streamed response (SSE/chunked) that sends bytes, such as heartbeats, more often than the timeout can outlive 30–120 s total. | https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/DownloadDistValuesOrigin.html | AWS docs | undated | 2026-11-07 | high | limit |
| **Response completion timeout** (launched July 2025) is an optional total-duration cap. If unset, "CloudFront doesn't enforce a maximum value". Leave it unset, or set it high, for long streamed responses. | same + https://aws.amazon.com/about-aws/whats-new/2025/07/amazon-cloudfront-origin-response-timeout-controls/ | AWS docs / What's New | 2025-07 | 2026-11-07 | high | limit |
| Keep-alive timeout: default 5 s, range 1–300 s (adjustable). Connection timeout 1–10 s (default 10); connection attempts 1–3 (default 3). | https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/cloudfront-limits.html ; https://docs.aws.amazon.com/general/latest/gr/cf_region.html | AWS docs | undated | 2026-11-07 | high | limit |
| WebSocket connections through CloudFront have a 10-minute idle timeout, which is not adjustable. | same | AWS docs | undated | 2026-11-07 | high | limit |
| **ALB idle timeout: default 60 s, range 1–4000 s.** | https://docs.aws.amazon.com/elasticloadbalancing/latest/application/edit-load-balancer-attributes.html ; https://docs.aws.amazon.com/elasticloadbalancing/latest/APIReference/API_LoadBalancerAttribute.html | AWS docs | undated | 2026-11-07 | high | limit |
| **Implication (synthesis, not a single-source claim):** a silent 120–300 s POST /v1/ask through CloudFront fails at the response timeout (30 s by default, 120 s at most without an approved increase), even with the ALB idle timeout raised. The options are: (a) async job, returning 202 + job id with polling (or SSE for progress); (b) SSE/chunked streaming with heartbeats shorter than the response timeout, completion timeout unset, and ALB idle timeout ≥ the heartbeat gap; (c) request a quota increase above 120 s (availability not confirmed); (d) route that call to a separate API hostname straight to the ALB, which brings back CORS and bypass-protection trade-offs. | derived from rows above | — | — | 2026-11-07 | medium | pattern |

## 7. WAF on CloudFront

| Claim | Source | Publisher | Pub date | Accessed | Conf. | Class |
|---|---|---|---|---|---|---|
| AWS WAF pricing: **$5/web ACL/month + $1/rule (or rule group) per month + $0.60 per million requests**, billed on top of CloudFront. Common Bot Control: first 10M requests/month free, then $10/month + $1/M. Targeted Bot Control costs more. CAPTCHA is $0.40 per 1,000 attempts. | https://aws.amazon.com/waf/pricing/ | AWS | undated | 2026-11-07 | high | cost |
| A small internal tool with a web ACL, a few managed rule groups and an IP-set allow rule (corporate egress IPs) would cost roughly $10–15/month before request fees. This is an estimate from the rates above, not a quoted figure. | derived | — | — | 2026-11-07 | medium | cost |
| Max 100 resource associations per web ACL (adjustable). | https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/cloudfront-limits.html | AWS docs | undated | 2026-11-07 | high | limit |

## Leads worth chasing
- Confirm whether **61–120 s response timeout needs a quota ticket** (CDK says yes; the quotas page says the range is 1–120). Also confirm whether AWS grants **increases beyond 120 s** (the old guidance was "up to 180 s"; not verified this run). Check Service Quotas L-AECE9FA7 in the target account.
- Do **VPC origins** honor the same response-timeout range? The CDK `VpcOriginConfigProperty` lists a 30 s default; its maximum was not confirmed.
- A primary AWS doc or blog on **SSE through CloudFront**: caching disabled, `Cache-Control: no-cache`, compression interaction (gzip may buffer the stream), HTTP/2 behavior.
- The **official MSAL.js CSP guidance** (msal-browser docs on iframes and `system.iframeHashTimeout`). Check whether MSAL v4/v5 still uses iframes for silent renewal with third-party-cookie blocking, which affects whether frame-src is needed at all.
- The AWS re:Post Knowledge Center SPA article in English (fetch returned 403) and CloudFront's own docs on per-behavior error handling.
- WAF geo-match/IP-set rule docs, and **CloudFront geo restriction** (free, distribution-level). Not retrieved this run.
- Whether **CloudFront flat-rate pricing plans** bundle WAF. The quotas page mentions flat-rate plans exist; the WAF pricing page doesn't mention them.

## Looked for but could not find
- An official Microsoft document listing the CSP directives MSAL.js needs. Only GitHub issues and community PRs were found.
- An AWS doc stating that custom error responses can't be scoped per behavior. This is community-sourced only.
- Official confirmation of a 180 s (or any >120 s) response-timeout ceiling.
- An explicit AWS doc recommending Block Public Access ON together with OAC. It is implied, not quoted.
- AWS docs confirming the AllViewerExceptHostHeader + CachingDisabled recipe for an ALB `/api/*` behavior.
