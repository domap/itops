# Ingestion Pipelines: Low-Level Design

Indexing Ivanti incidents, problems and change requests, Confluence / SharePoint SOPs and their
attachments into OpenSearch. There is one pipeline and one index per document type, and retrieval reads
them all through the `itops-knowledge` alias.

| | |
|---|---|
| Status | Draft 0.4 (2026-12-10): reconciled with the *OpenSearch Hybrid Search Knowledge Platform LLD v2.0* (expert review) |
| Pipelines | `incident`, `problem`, `change`, `sop`, `sop-attachment` (§3) |
| Indexes | `itops-incidents`, `itops-problems`, `itops-changes`, `itops-sops`, `itops-sop-attachments`, behind the read alias `itops-knowledge` (§3.5) |
| Consumer | itops retrieval service (`docs/low-level-design.md`) |
| Field source | *Field Mapping List* (Ivanti ITSM fields → API fields → vector DB treatment, plus standard chunk metadata) |
| Review record | Each point of the expert LLD and what this design did with it: §15 |
| Contract | `infra/opensearch/index-mapping.json` v1 today; **v2 proposed in §3.4–§3.5**: new fields and an index template shared by the five indexes (needs a change on both sides) |
| Hard limit | **Every chunk is at most 600 tokens, measured on the exact text sent to the embedding model** |

---

## 1. Purpose and scope

The retrieval service never writes to the index (`docs/project-context.md`). This document designs the
five separate pipelines that do, one per document type. Each one runs connectors, normalisation,
redaction, enrichment, linking, chunking, embedding and indexing for its own type, into its own index.

**In scope:** incidents, problems, change requests (Ivanti Neurons for ITSM), SOPs and runbooks
(Confluence pages, SharePoint pages and documents), SOP attachments (PDF, DOCX, PPTX, XLSX, images,
with OCR); full and incremental loads; deletes; validation.

**Out of scope:** retrieval, ranking and answer generation; access control per document (not in v1);
configuration items; incident attachments (low priority, later).

**Design rules**
1. The fields per doc type follow the Field Mapping List. Each source field is either **vectorised**
   (goes into the chunk body, and so into the embedding and BM25) or **metadata** (a structured index
   field used for filters, lookups and display, never embedded). Where a v1 contract field already holds
   the same thing, the pipeline writes the v1 name, so retrieval keeps working. Fields with no v1
   equivalent are the **contract v2 additions** in §3.4. They are written only after both sides adopt
   v2 (mapping, `models.py`, `tests/test_index_contract.py`).
2. 600 tokens is a hard cap on `header + body` (the embedded text, §6.1), not a target.
3. Redaction runs **before** chunking and embedding. Token counts, vectors and stored text are all
   computed on redacted text.
4. Chunk ids are deterministic, so a re-run converges to the same index state.
5. Ivanti conventions (canonical ids, status names) come from one shared module, the same rules as
   `src/itops_agent/retrieval/ivanti.py`. They are not re-implemented.
6. One pipeline per doc type. A pipeline owns its connector calls, normaliser, schedule, watermark,
   manifest partition, dead-letter queue, metrics and alarms. Pipelines share stage **code** (redact,
   chunk, validate, embed, index) but no runtime state, and none waits on another. A failure, backfill
   or redeploy of one does not stop the others.
7. Only **eligible** records are indexed. Each pipeline has an eligibility rule on status (§3.2). A
   record that leaves its eligible status is removed from the index (§9.2).
8. One index per doc type, all built from one shared index template, so every field has the same
   name and type in every index. Retrieval searches the `itops-knowledge` alias and never names a
   physical index (§3.5).
9. Nothing is lost silently. The raw API response is kept in the raw landing, and the full redacted
   normalised record is kept in the parent repository (§3.6). The index holds the cleaned, searchable
   form. Anything dropped on the way (receipt blocks, outgoing emails, rows over a cap) is counted in
   metrics and marked on the chunk with `composition_truncated`.

---

## 2. Source inventory

### 2.1 Profile of the incident export (`INC - General Template`)

Measured on the 3,362-row export (`infra/opensearch/"itops-sample-data.json"`, the same format as
`Historical Incidents.json`). Token figures use chars ÷ 4.

| Measure | Value | Design consequence |
|---|---|---|
| Rows / named columns | 3,362 / 24 (+4 unnamed, always null: positions 7, 9, 10, 12) | Map columns **by header name**, never by position |
| Subject + Resolution length | p50 171 chars, p90 303, p99 595, max 5,798 | ~99.9% of incidents are **one chunk**; the splitter is for outliers and future fields |
| Records over 600 tokens (with ~120-token header + labels) | 3 | Receipts, raw logs, a meeting transcript (§5.1.3) |
| `(Automatically Closed)` suffix | 3,356 of 3,362 | Strip it; it is noise in every vector |
| Status | Closed 3,356; Logged 4; Waiting for 3rd Party 1; Resolved 1 | Only `Closed` is eligible: 3,356 indexed, 6 skipped (§5.1.2) |
| Priority | P3 3,226; P2 135; P1 1 | Keep as `"1"`..`"5"` |
| "Duplicate Incident of NNNNNNN" | 45 | INC → INC link into `related_ids` |
| Other incident numbers in text ("parent inc 1710422") | 94 records | Extract to `related_ids` |
| PRB / CHG ids in text | **0** | Problem / change links must come from the Ivanti relationship API (§7) |
| "known issue / linking to problem ticket" with no id | 88 | Same: the text never carries the problem number |
| IFAR-formatted resolutions (`I - / F - / A - / R -`, `Issue: / Found: / Action: / Result:`) | 112 | Parse into labelled lines (§5.1.3) |
| Templated alert subjects (QuantumMetric, ControlM, ECOM_*, SolarWinds, Struxureware, WUG…) | 660 | Index all, normalise subjects; see alert storms §5.1.5 |
| Distinct subjects after removing digits / `Person_n` | 1,585 of 3,362 | Heavy repetition; embedding cache by hash pays off (§8) |
| Emails / UPS tracking numbers in Resolution | 36 / 28 | Redact (§4) |
| `Person_nnnn` tokens in Subject | 1,736 | Already pseudonymised; replace with `[PERSON]` |
| Created On range | 2026-09-01 → 2026-10-06 | Only 5 weeks of history; plan the backfill (§10) |
| Fields **missing** from the export | Description, Journal / Notes, Linked records, URL | Taken from the Ivanti API instead: Description is the API field `Symptom`, notes come from `IncidentContainsJournal` (§5.1) |

### 2.2 Source systems

All Ivanti calls go to `https://{tenant}.ivanticloud.com`. The Field Mapping List was written against
the staging tenant.

| Pipeline (doc type) | System | Access | Change feed |
|---|---|---|---|
| incident | Ivanti Neurons for ITSM | Record: `/api/odata/businessobject/incidents` (paged with `$top` / `$skip`; export as fallback)<br/>Journal: `/api/odata/businessobject/Incidents('{RecId}')/IncidentContainsJournal`<br/>Attachments (v2, low priority): `/handlers/DownloadAttachmentHandler.ashx?objectid={attachment_id}` | `LastModDateTime gt {watermark}` |
| problem | Ivanti | Record: `/api/odata/businessobject/problems` (one record: `$filter=ProblemNumber eq {n}`)<br/>Tasks: `/api/odata/businessobject/Problems('{RecId}')/ProblemContainsTask` | same |
| change | Ivanti | Record: `/api/odata/businessobject/Changes` (one record: `$filter=ChangeNumber eq {n}`)<br/>Tasks: `/api/odata/businessobject/Changes('{RecId}')/ChangeContainsTask`<br/>Attachments (v1, high priority, Excel only): `/api/odata/businessobject/Changes('{RecId}')/ChangeContainsAttachment`, then the download handler | same |
| incident, problem, change (links) | Ivanti | relationship endpoints (`IncidentAssociatedProblem`, `ProblemAssociatedChange`, `IncidentAssociatedChange`, parent / child incident); for problems also the `CausedByChange` / `ChangeNumber` fields | each pipeline pulls the relationships of its own changed records (§7) |
| sop | Confluence (Cloud or Data Center) | REST v2 pages in configured spaces, `body-format=storage` | CQL `lastmodified > {watermark}` |
| sop | SharePoint Online | Microsoft Graph sites / drives / pages | Graph `delta` token |
| sop-attachment | Confluence attachments, SharePoint library files | Confluence `/wiki/api/v2/pages/{id}/attachments` + download; Graph `driveItem` content | The attachment queue the `sop` pipeline writes (§3.6); weekly reconciliation as a safety net |

Ivanti relationship and business object names vary by tenant configuration. Confirm them against the
tenant's metadata (`/api/odata/$metadata`) before building the connector.

- The change feed pulls **every** modified record, not only eligible ones. A record that moved out of its
  eligible status (an incident reopened, a scheduled change cancelled) has to be seen so it can be removed.
- Child calls (journal, tasks, attachments) use the record's `RecId`, the Ivanti GUID. It is stored as
  `source_record_id` (§3.4).

---

## 3. Pipeline architecture

Five pipelines, each writing to its own index. Each is a separate scheduled job with its own state.
Their `parent_id` ranges never overlap (`ivanti:INC-…`, `ivanti:PRB-…`, `ivanti:CHG-…`,
`confluence:{page}` / `sharepoint:{site}:{item}`, and `…:att:{id}` for attachments), so they never
write the same document.

```mermaid
flowchart LR
  subgraph PI[incident pipeline]
    direction LR
    I1[Ivanti connector<br/>incidents + their links] --> I2[normalize/incident] --> I3[shared stages]
  end
  subgraph PP[problem pipeline]
    direction LR
    P1[Ivanti connector<br/>problems + their links] --> P2[normalize/problem] --> P3[shared stages]
  end
  subgraph PC[change pipeline]
    direction LR
    C1[Ivanti connector<br/>changes + their links] --> C2[normalize/change] --> C3[shared stages]
  end
  subgraph PS[sop pipeline]
    direction LR
    S1[Confluence connector] --> S3[normalize/sop]
    S2[SharePoint connector] --> S3
    S3 --> S4[shared stages]
  end
  subgraph PA[sop-attachment pipeline]
    direction LR
    A1[Attachment fetcher] --> A2[extract + OCR] --> A3[shared stages]
  end
  S3 -. attachment queue .-> A1
  I3 --> XI[(itops-incidents)]
  P3 --> XP[(itops-problems)]
  C3 --> XC[(itops-changes)]
  S4 --> XS[(itops-sops)]
  A3 --> XA[(itops-sop-attachments)]
  XI & XP & XC & XS & XA --- AL{{alias<br/>itops-knowledge}}
  AL --> RS[retrieval service<br/>read only]
```

Every pipeline runs the same stage sequence. "Shared stages" above is the part from Redact onwards:

```mermaid
flowchart LR
  CN[Connect] --> RAW[(Raw landing<br/>S3, immutable JSON<br/>prefix per pipeline)]
  RAW --> N[Normalise<br/>→ CanonicalRecord]
  N --> R[Redact<br/>PII / PCI / credentials]
  R --> PR[(Parent repository<br/>S3, redacted record)]
  R --> EN[Enrich<br/>applications, systems, keywords]
  EN --> L[Link<br/>related_ids]
  L --> C[Chunk<br/>≤ 600 tokens]
  C --> V[Validate<br/>contract + token cap]
  V -->|ok| E[Embed<br/>Titan V2 1024-d]
  V -->|fail| DLQ[(Dead-letter queue<br/>per pipeline)]
  E --> X[Index<br/>bulk upsert per parent]
  X --> M[Manifest + metrics<br/>per pipeline]
```

| Stage | Module (pipeline repo) | Per pipeline or shared | Input → output |
|---|---|---|---|
| Pipeline definition | `pipelines/{incident,problem,change,sop,sop_attachment}.py` | per pipeline | A `PipelineSpec` (§3.2) wiring the stages below |
| Connect | `connectors/{ivanti,confluence,sharepoint}.py` | shared client code; each pipeline calls only its own business object or source | API → raw JSON per record in S3 (`raw/{pipeline}/{system}/{id}/{modified}.json`) |
| Normalise | `normalize/{incident,problem,change,sop,sop_attachment}.py` | per pipeline | raw → `CanonicalRecord` (§3.1). For attachments, text extraction and OCR (§5.5) |
| Redact | `redact.py` | shared rules, same for every pipeline | text fields → redacted text + per-rule counts |
| Store parent | `parents.py` | shared code | redacted `CanonicalRecord` → `parents/{doc_type}/{parent_id}/{content_hash}.json` (§3.6) |
| Enrich | `enrich.py` | shared code; dictionaries shared, rules per pipeline | text + fields → `application_names`, `system_names`, `keywords` (§5.6) |
| Link | `link.py` | shared code; link sources set per pipeline (§7) | relationships + text references → `related_ids` |
| Chunk | `chunking/{tokens,splitter}.py` | shared code; tunables set per pipeline (§12) | `CanonicalRecord` → `Chunk[]` |
| Validate | `validate.py` | shared checks + per-pipeline checks (§11) | `Chunk` → ok, or that pipeline's DLQ with a reason |
| Embed | `embed.py` | shared code and cache; concurrency per pipeline | header + body → 1024-d vector (cached) |
| Index | `index.py` | shared code; target index per pipeline (§3.5) | chunks → `_bulk` into the pipeline's own index, stale-chunk cleanup |
| State | `state.py` | shared code; every key is prefixed with the pipeline name | watermarks, manifest (`parent_id → content_hash, chunk_count`), run lock |

**Runtime.** One container image, five scheduled jobs (ECS Fargate tasks or AWS Batch jobs started by
EventBridge), each started as `ingest run --pipeline {incident|problem|change|sop|sop-attachment}`. Within a job the
stages stream in-process and S3 is the replay point. Re-processing a day only needs that pipeline's raw
landing; the APIs are not called again.

- A run takes a lock (`{pipeline}:lock` in DynamoDB), so one pipeline never runs twice at once. Different
  pipelines run in parallel freely.
- The three Ivanti pipelines share one tenant rate limit and cannot share an in-process limiter, so their
  schedules are staggered (§10) and each gets its own share of the request budget (§12).
- One image means a shared-stage fix reaches all five on the next deploy. A change to one normaliser
  only needs that pipeline's doc type re-processed (§9.3).

### 3.1 CanonicalRecord (internal, not indexed)

Every pipeline normalises to one shape. That is what lets the redact, chunk, validate, embed and index
stages be shared code.

```python
@dataclass
class Section:
    name: str          # "Issue", "Resolution", "Root cause", "Backout plan", "Failover > Verify"
    text: str          # redacted, cleaned
    kind: Literal["prose", "steps", "table", "tree", "code", "kv"]  # drives split rules (§6.3)
    role: ChunkRole    # "subject", "description", "resolution", "notes", "rca", "tasks", ... (§3.4)

@dataclass
class CanonicalRecord:
    parent_id: str     # ivanti:INC-1710304 | confluence:98765 | sharepoint:{site}:{item}
    doc_type: DocType; source_system: SourceSystem
    record_id: str | None; record_number: str | None; source_record_id: str | None  # Ivanti RecId
    title: str; summary: str | None; url: str | None
    status: str | None; priority: str | None; service: str | None
    category: str | None; subcategory: str | None
    owner_team: str | None; known_error: bool | None; version: str | None
    created_at: datetime | None; updated_at: datetime | None; resolved_at: datetime | None
    eligibility: str                 # the rule that admitted the record, e.g. "incident:closed" (§3.2)
    metadata: dict[str, Any]         # the type-specific metadata fields of §5 (cause_code, stores_affected…)
    related_ids: list[str]
    sections: list[Section]          # vectorised fields only, in reading order
    content_hash: str                # sha256 of everything above, for change detection
```

Fields shared by every chunk of a record (title, status, service, dates, related_ids, the type-specific
metadata and so on) are copied onto each chunk. That is how `parent_id` filtering and per-chunk metadata
filters keep working. Only `sections` is chunked and embedded.

### 3.2 Pipeline definitions

Each pipeline is one `PipelineSpec`. Adding a doc type later means adding a spec and a normaliser, not
editing the others.

```python
@dataclass(frozen=True)
class PipelineSpec:
    name: Literal["incident", "problem", "change", "sop", "sop-attachment"]
    doc_type: DocType                # sop-attachment writes doc_type "sop" (§5.5)
    index: str                       # its physical index family, e.g. "itops-incidents" (§3.5)
    eligibility: Callable[[RawRecord, datetime], str | None]   # rule name, or None = not indexed
    sources: list[Source]            # connector + change feed + its own watermark key
    normalizer: Callable[[RawRecord], CanonicalRecord]
    link_sources: list[LinkSource]   # relationship endpoints and text patterns (§7)
    extra_checks: list[Check]        # on top of the shared validation (§11)
    chunking: ChunkSettings          # per-pipeline overrides of the §12 defaults
    schedule: str                    # EventBridge expression (§10)
```

| | incident | problem | change | sop | sop-attachment |
|---|---|---|---|---|---|
| Index (§3.5) | `itops-incidents` | `itops-problems` | `itops-changes` | `itops-sops` | `itops-sop-attachments` |
| Sources | Ivanti `incidents` + journal (export as fallback) | Ivanti `problems` + tasks | Ivanti `changes` + tasks + Excel attachments | Confluence spaces; SharePoint sites | Attachments of indexed SOP pages and library files |
| **Eligibility** (only these are indexed) | Status ∈ `Resolved`, `Closed` | Status ∈ `Known Error`, `Resolved`, `Closed`, or the final-RCA-uploaded value (§14) | Status ∈ `Implemented`, `Implemented with Issues`; or `Scheduled` **once the window has started** (`ScheduledStartDate ≤ now`) | every page in an allow-listed space or site | its page is indexed; supported format (§5.5) |
| Normaliser and cleaning | §5.1 (receipts, logs, IFAR, alert subjects, journal filter) | §5.2 (problem statement, root cause analysis, tasks) | §5.3 (change window, RFC steps, post-implementation review, tasks, Excel) | §5.4 (HTML / docx / pdf → heading sections, procedures, decision trees) | §5.5 (PDF, DOCX, PPTX, XLSX, OCR) |
| Link sources | relationship API; "Duplicate Incident of"; incident numbers in text | relationship API; `ChangeNumber` / `CausedByChange`; refs in text | relationship API; refs in text | ticket refs in text only | ticket refs in text; parent page id |
| Extra validation | `record_id` is `INC-…`; status eligible; `created_at` set | `record_id` is `PRB-…`; status eligible | `record_id` is `CHG-…`; status eligible; `change_window_start` set | `record_id` empty; `breadcrumb`, `version`, `updated_at` set | `parent_id` ends `:att:{id}`; extracted text ≥ `ATTACHMENT_MIN_CHARS` |
| Typical chunks per record | 1–2 (more with long notes) | 2–4 | 3–6 (more with Excel attachments) | 10–12 | 2–30 |
| Schedule (§10) | every 15 min | every 15 min | every 15 min (+ hourly window-start sweep) | hourly | hourly, after `sop` |
| Raw landing prefix | `raw/incident/ivanti/` | `raw/problem/ivanti/` | `raw/change/ivanti/` | `raw/sop/{confluence,sharepoint}/` | `raw/sop-attachment/{confluence,sharepoint}/` (original files) |
| State, DLQ, metrics | `incident:*` | `problem:*` | `change:*` | `sop:*` (one watermark per source) | `sop-attachment:*` |

The `sop` pipeline has two sources. Each keeps its own watermark, so a Confluence outage does not hold
back SharePoint pages, and the reverse.

**Eligibility notes**
- **Incidents.** `Resolved` is included as well as `Closed`: a resolved incident already has its
  resolution, and waiting for auto-close (days) would delay the freshest fixes. Open incidents are still
  not indexed (§14).
- **Problems.** `Known Error` problems are indexed because their workaround is what engineers need during
  an incident; `known_error` is set to `true` from that status (or the tenant's flag). The Field Mapping
  List's "final RCA uploaded" status is also eligible if it is a distinct value.
- **Changes.** Future scheduled changes are **not** indexed (expert LLD §14.3). But a change stays
  `Scheduled` in Ivanti while it is being implemented and often for hours after, and those are exactly the
  changes that correlate with tonight's incidents. So a `Scheduled` change becomes eligible when its window
  starts. Its `LastModDateTime` does not move at that moment, so the change pipeline runs an hourly sweep:
  `Status eq 'Scheduled' and ScheduledStartDate le {now} and ScheduledStartDate gt {last sweep}`.
  A change cancelled after its window started is removed as usual.

### 3.3 What crosses pipeline boundaries

| Shared thing | Why it is safe |
|---|---|
| The indexes | Each pipeline writes only to its own index family (§3.5). Deletes and reconciliation also filter on the pipeline's `doc_type` and `parent_id` prefix (§9), as a second guard |
| The `itops-knowledge` alias | Read-only for retrieval. Pipelines never write through it; they only move their own member during a rebuild (§9.3) |
| The index template | One template for all five indexes. A field change is made once, and a rebuild of each index picks it up |
| The embedding cache | Keyed by content hash, so a hit is correct whichever pipeline wrote it |
| Bedrock and Ivanti quotas | Split by per-pipeline concurrency and request budgets (§12); the total stays under the account and tenant limits |
| `related_ids` | Each pipeline writes only the outgoing links of its own records. A link to a record another pipeline has not indexed yet is kept (§7), so there is no ordering between pipelines |
| The index contract and embed-text composition | Fixed for all five. A change to either is a rebuild of every index (§9.3) |
| Enrichment dictionaries (§5.6) | Versioned config shared by all pipelines; a dictionary change is recorded in `chunking_policy_version` and re-applied per pipeline |

### 3.4 Standard chunk metadata and contract v2

The Field Mapping List defines standard fields stored on **every** chunk, whatever its doc type. Most
already exist in contract v1 under another name. The pipeline writes the v1 name and does not duplicate
the field. The rest are new.

| Group | Field Mapping List name | Index field | v1 / v2 | Type | Value |
|---|---|---|---|---|---|
| Identity and source | `document_id` | `parent_id` | v1 | keyword | `ivanti:INC-1710304`, `confluence:98765`… |
| | `chunk_id` | `chunk_id` | v1 | keyword | `{parent_id}#{chunk_index}` |
| | `chunk_ordinal` | `chunk_index` | v1 | integer | 0..n |
| | `source_system` | `source_system` | v1 | keyword | `ivanti`, `confluence`, `sharepoint` |
| | `source_record_id` | `source_record_id` | **v2** | keyword | Ivanti `RecId`; Confluence page id; SharePoint `{siteId}:{itemId}`. `record_id` / `record_number` (`INC-1710304` / `"1710304"`) stay as in v1 |
| | `source_version` | `version` | v1 | keyword | SOP page version; for Ivanti, `LastModDateTime` |
| | `source_reference_url` | `url` | v1 | keyword, not indexed | Link to the record or page |
| | `record_type` | `doc_type` | v1 | keyword | `incident`, `problem`, `change`, `sop` |
| Source timestamps | `source_created_at` | `created_at` | v1 | date | |
| | `source_last_modified_at` | `updated_at` | v1 | date | |
| | `source_resolved_at` | `source_resolved_at` | **v2** | date | Incident `ResolvedDateTime`; problem resolved date if the tenant has one; empty for changes and SOPs |
| | `change_window_start` | `change_window_start` | **v2** | date | Change `ScheduledStartDate` |
| | `change_window_end` | `change_window_end` | **v2** | date | Change `ScheduledEndDate` |
| Vector | `chunk_text` | `body` | v1 | text | The chunk body (no header) |
| | `chunk_vector` | `embedding` | v1 | knn_vector 1024 | |
| | `chunk_token_count` | `chunk_token_count` | **v2** | integer | Titan `inputTextTokenCount` of header + body (§6.2) |
| | `chunk_role` | `chunk_role` | **v2** | keyword | Role of the chunk's first section (values below) |
| | `composition_truncated` | `composition_truncated` | **v2** | boolean | `true` if anything was cut to build the chunk: header title truncated, log condensed, Excel rows capped, value cut with `…` |
| Integrity and lifecycle | `content_hash` | `content_hash` | **v2** | keyword | sha256 of the whole `CanonicalRecord` (same on every chunk of a record) |
| | `chunk_hash` | `chunk_hash` | **v2** | keyword | sha256 of the embed text; also the embedding cache key (§8) |
| | `schema_version` | `schema_version` | **v2** | keyword | Contract version, `"2"` |
| | `is_current` | `is_current` | **v2** | boolean | `true` while the record is live and eligible. Set to `false` when it is deleted at source or leaves its eligible status; hard-deleted 7 days later (§9.2) |
| | `eligibility` | `eligibility` | **v2** | keyword | The rule that admitted it: `incident:resolved`, `incident:closed`, `problem:known_error`, `problem:resolved`, `problem:closed`, `problem:final_rca`, `change:implemented`, `change:implemented_with_issues`, `change:scheduled_started`, `sop:allow_listed`, `sop:attachment` |
| Processing and governance | `sanitization_status` | `sanitization_status` | **v2** | keyword | `redacted` (at least one rule fired) or `clean`. A chunk that fails the post-redaction scan is never indexed (§11) |
| | `sanitization_policy_version` | `sanitization_policy_version` | **v2** | keyword | Version of the redaction rule set (§4) |
| | `chunking_policy_version` | `chunking_policy_version` | **v2** | keyword | Version of the chunker and its settings for this pipeline (§6, §12) |
| | `embedding_model_id` | `embedding_model_id` | **v2** | keyword | `amazon.titan-embed-text-v2:0` |
| | `embedding_model_version` | `embedding_model_version` | **v2** | keyword | Embedding settings and header recipe, e.g. `1024-norm/header-1` |
| | `pipeline_version` | `pipeline_version` | **v2** | keyword | Container image tag (git sha) |
| | `ingestion_run_id` | `ingestion_run_id` | **v2** | keyword | `{pipeline}:{run start ISO}` |
| | `indexed_at` | `indexed_at` | **v2** | date | When this chunk was written |

The policy and version fields make re-processing targeted. For example, "every chunk with an old
`chunking_policy_version`" is one query, and only those parents are rebuilt.

**`chunk_role` values**

| Doc type | Roles |
|---|---|
| incident | `subject`, `description`, `resolution`, `notes` |
| problem | `problem_statement`, `description`, `business_impact`, `workaround`, `root_cause`, `resolution`, `five_whys`, `contributing_factors`, `tasks` |
| change | `summary`, `description`, `impact`, `rfc_execution`, `rfc_backout`, `rfc_testing`, `pir`, `tasks`, `attachment` |
| sop | `section`, `procedure`, `decision_tree`, `table` |
| sop (attachments) | `attachment_text`, `attachment_ocr`, `attachment_slide`, `attachment_table` |

**Enrichment metadata (v2, all doc types).** From the expert LLD §7, extracted deterministically in the
Enrich stage (§5.6). Unlike the type-specific fields below, these **are** searched lexically, so a store
number or application name in a question finds the record even when it is not in the body text.

| Index field | Type | Value |
|---|---|---|
| `application_names` | keyword, lowercase normalizer | Canonical application names from the dictionary: `jda`, `oms`, `mao`, `sterling`, `wms`, `pos`… |
| `system_names` | keyword, lowercase normalizer | Server names (`server_061`), store ids (`lft 0994`), environment ids, brand codes found in the text |
| `keywords` | keyword, lowercase normalizer | Up to 10 further dictionary terms (error codes, job names such as ControlM jobs) |

The expert LLD's other enrichment fields map onto fields that already exist: `brand` → `affected_brands`,
`environment` → `source_environment` / `target_environment`, `service` and `category` → the v1 fields,
`assignment_group` → `owner_team` (the contract deliberately has no `assignment_group`), ticket ids →
`related_ids`. Its `entity_names` is folded into `keywords`, because it had no definition distinct from it.

**Type-specific metadata (v2).** These are the fields the Field Mapping List marks "metadata" that
have no v1 equivalent. They are keyword fields (filter and exact match) and are not embedded.

| Index field | Type | incident | problem | change |
|---|---|---|---|---|
| `subcategory` | keyword | Subcategory | — | — |
| `cause_code` | keyword | Cause Code | CauseCode | — |
| `problem_type` | keyword | — | TypeOfProblem | — |
| `caused_by_change` | boolean | — | CausedByChange | — |
| `affected_brands` | keyword[] | — | `Brand_affectedbrandname` (e.g. `Brand_Chicos`) | Affected brands |
| `stores_affected` | keyword[] | — | — | StoreAffected |
| `dcs_affected` | keyword[] | — | — | DistributionCenterAffected |
| `source_environment` / `target_environment` | keyword | — | — | Source & Target environment |
| `task_ids` | keyword[] | — | Task ID (per task) | — |
| `task_teams` | keyword[] | — | Team assigned to (per task) | team (per task) |
| `task_statuses` | keyword[] | — | — | Status (per task) |

Task fields are lists because one record has many tasks. A task's subject is vectorised in the record's
`tasks` section, with its id, status and team as a label on the same line.

**v2 mapping additions** (part of the shared index template, §3.5, when both sides adopt v2):

```json
{
  "source_record_id": {"type": "keyword"},
  "source_resolved_at": {"type": "date"},
  "change_window_start": {"type": "date"},
  "change_window_end": {"type": "date"},
  "chunk_token_count": {"type": "integer"},
  "chunk_role": {"type": "keyword"},
  "composition_truncated": {"type": "boolean"},
  "content_hash": {"type": "keyword"},
  "chunk_hash": {"type": "keyword"},
  "schema_version": {"type": "keyword"},
  "is_current": {"type": "boolean"},
  "eligibility": {"type": "keyword"},
  "sanitization_status": {"type": "keyword"},
  "sanitization_policy_version": {"type": "keyword"},
  "chunking_policy_version": {"type": "keyword"},
  "embedding_model_id": {"type": "keyword"},
  "embedding_model_version": {"type": "keyword"},
  "pipeline_version": {"type": "keyword"},
  "ingestion_run_id": {"type": "keyword"},
  "indexed_at": {"type": "date"},
  "subcategory": {"type": "keyword"},
  "cause_code": {"type": "keyword"},
  "problem_type": {"type": "keyword"},
  "caused_by_change": {"type": "boolean"},
  "affected_brands": {"type": "keyword"},
  "stores_affected": {"type": "keyword"},
  "dcs_affected": {"type": "keyword"},
  "source_environment": {"type": "keyword"},
  "target_environment": {"type": "keyword"},
  "task_ids": {"type": "keyword"},
  "task_teams": {"type": "keyword"},
  "task_statuses": {"type": "keyword"},
  "application_names": {"type": "keyword", "normalizer": "itops_lower"},
  "system_names": {"type": "keyword", "normalizer": "itops_lower"},
  "keywords": {"type": "keyword", "normalizer": "itops_lower"},
  "attachment_file_name": {"type": "keyword"},
  "attachment_media_type": {"type": "keyword"},
  "ocr_confidence": {"type": "float"}
}
```

`itops_lower` is a keyword normalizer (`lowercase`, `asciifolding`) added to the template's analysis
settings. The three attachment fields are filled only by the `sop-attachment` pipeline (§5.5).

**What retrieval has to change for v2**
- `models.py` and `tests/test_index_contract.py` updated together with the mapping (project rule).
- One filter in `retrieval/search.py`: `is_current: true`.
- Change correlation filters and decays changes by `change_window_start` instead of `updated_at`. This
  replaces the `implemented_at` field proposed in earlier drafts.
- Optional new filters: `affected_brands`, `stores_affected`, `dcs_affected`, `cause_code`.
- Lexical query: add `application_names^3`, `system_names^3`, `keywords^1.5` to the `multi_match` field
  list, next to the existing boosts (`record_id^6, title^3, service^2.5, category^2, summary^2,
  breadcrumb^2, body`). The expert LLD's shorter list (title, chunk text, keywords only) is not adopted:
  it would drop exact id matching and the service, category and breadcrumb boosts (§15).
- `ITOPS_OPENSEARCH_INDEX` points at the alias `itops-knowledge` (unchanged name), and the lexical
  query is sent with `search_type=dfs_query_then_fetch` (§3.5).

Until v2 is live, the pipelines write only the v1 fields. The v1 fallbacks are noted in §5.

### 3.5 Index layout: one index per doc type behind one alias

Adopted from the expert LLD (§3.2, §3.3). This replaces the single physical index of earlier drafts.

| Physical index (live name) | Written by | `doc_type` | Primary shards | Replicas |
|---|---|---|---|---|
| `itops-incidents-v{n}` | incident | `incident` | 1 | 1 |
| `itops-problems-v{n}` | problem | `problem` | 1 | 1 |
| `itops-changes-v{n}` | change | `change` | 1 | 1 |
| `itops-sops-v{n}` | sop | `sop` | 1 | 1 |
| `itops-sop-attachments-v{n}` | sop-attachment | `sop` | 1 | 1 |

All five are members of the read alias **`itops-knowledge`**. Each pipeline also has a write alias
(`itops-incidents`, `itops-problems`…) pointing at its current physical index, so a rebuild swaps one
alias per pipeline (§9.3).

**Why per-type indexes** (the gains are real, at a cost that is small if the rules below are followed):
- Rebuild one doc type by building a new index and swapping one alias member. No `_reindex` copy of the
  other types.
- Retention, shard count and HNSW settings per type, for example a short retention for attachments.
- A k-NN query filtered to a small doc type (problems are a few hundred records) searches a small graph
  instead of filtering a large one. With efficient filtering this mostly affects latency, not recall.
- Attachments can carry OCR fields without adding them to the other indexes' documents.

**Rules that keep five indexes behaving like one**
1. **One index template** (`infra/opensearch/index-template.json`, replacing `index-mapping.json`) with
   the full field list, analyzers and the `itops_text` synonyms. Every index is created from it, and
   `dynamic: strict` stays. A field that only one type fills is still defined in all five, so
   `multi_match` and filters behave the same across the alias.
2. **Same embedding model, dimensions and space type in every index.** k-NN scores from different
   indexes are merged by score, so they must be comparable.
3. **Global BM25 statistics.** BM25 weights a word by how rare it is *in the index it is searched in*.
   "password" is common in incidents and rare in SOPs, so the same word would score differently per
   index, and small indexes would be favoured. Retrieval sends the lexical query with
   `search_type=dfs_query_then_fetch`, which computes term statistics over all shards of all five
   indexes first. At this corpus size the extra round trip costs a few milliseconds. Check that `hybrid`
   queries in `pipeline` mode accept it before relying on that mode.
4. **Retrieval keeps the `doc_type` filter.** It does not target physical indexes by name, so the index
   layout can change without a code change.

**Shard sizing (deviation from the expert LLD §17).** The LLD proposes 2 / 1 / 1 / 4 / 2 primaries. The
corpus is far smaller than that implies: about 1 M chunks at about 7 KB each (4 KB vector, 3 KB text
and metadata) is about 7 GB in total, against a 30–50 GB target **per shard**. Ten primaries would mean
every query fans out to ten mostly empty shards. Start every index at **1 primary, 1 replica**, and add
primaries (by rebuild) only when an index passes about 30 GB. SOPs are the smallest corpus, not the
largest.

**Vector settings** (expert LLD §10, adopted as the starting point and benchmarked, §14):

```json
"embedding": {
  "type": "knn_vector", "dimension": 1024,
  "method": {"name": "hnsw", "engine": "lucene", "space_type": "cosinesimil",
             "parameters": {"m": 24, "ef_construction": 128}}
}
```

with `ef_search` 100 per query (it must stay ≥ the query's `k`, which is 40). Moving from `faiss`
(m 16, ef_construction 256) to `lucene` is a mapping change, so it lands with the first build of the new
indexes. **Before switching, check the score scale.** Retrieval's gate `min_vector_score` 0.7 assumes a
score of `(1 + cosine) / 2`. Confirm the Lucene engine reports cosine scores on the same scale, and
re-tune the gate on the golden set if it does not.

**OpenSearch Serverless** has no aliases. There retrieval is configured with the comma-separated list
of the five collection index names, and a rebuild switches that config instead of an alias.

### 3.6 Parent repository and attachment queue

Adopted from the expert LLD §4. After redaction, every pipeline writes the full normalised record to S3
before chunking:

```
s3://{bucket}/parents/{doc_type}/{parent_id}/{content_hash}.json      # CanonicalRecord, redacted
s3://{bucket}/parents/{doc_type}/{parent_id}/current.json             # pointer to the latest hash
```

- The parent store holds **redacted** text only. Unredacted source data stays in the raw landing, which
  has tighter access and a shorter retention.
- Re-chunking, changing the embedding model or header, and rebuilding an index all start from the
  parent store. They need neither the source APIs nor re-normalisation.
- The retrieval service may later read `current.json` to show a full record or build citations. That is a
  read path for the future, not a dependency of the index.

**Attachment queue.** When the `sop` pipeline indexes a page, it writes one message per attachment of that
page to `s3://{bucket}/queues/sop-attachment/` (page id, attachment id, version, media type). The
`sop-attachment` pipeline consumes that queue on its own schedule. If the `sop` pipeline is down,
attachments simply wait. If the attachment pipeline is down, pages are still indexed. A page that is
removed also queues removal of its attachments.

---

## 4. Redaction

Runs in every pipeline, on every free-text field, before chunking. All five pipelines use the same rule
set and cannot switch rules off. The rule set is the one in
`scripts/prepare_sample_data.py`, promoted to a shared, tested module. It is applied in this order:

| Order | Rule | Replacement | Seen in export |
|---|---|---|---|
| 1 | Credentials (`password: x`, `pin = x`) | `password: [CREDENTIAL]` | yes |
| 2 | User / employee ids (`Desk Associate: 6892527`, leading `074749 \|` in subjects) | `[USER_ID]` | yes |
| 3 | Emails | `[EMAIL]` | 36 |
| 4 | SSN, card numbers (Luhn-checked), last-4, CVV, expiry, auth codes | `[SSN]`, `[CARD]`… | in receipts |
| 5 | Phone numbers, street addresses | `[PHONE]`, `[ADDRESS]` | in receipts |
| 6 | Order numbers, UPS tracking `1Z…` | `order [ORDER_ID]`, `[TRACKING_ID]` | 28 tracking |
| 7 | `Person_nnnn` pseudonyms | `[PERSON]` | 1,736 subjects |
| 8 | Personal names: subject prefix, cue words ("spoke to", "as per", "regards"), lone first names next to verbs, deny-list | `[NAME]` | "Manny Morales", "Kim", "Tracy"… |
| 9 | Receipt blocks (§5.1.3) | `[Receipt removed]` | 1708373 |

- Store numbers (`LFT 0994`, `CHS 646`) and server names (`SERVER_061`) are **kept**. They are
  operational identifiers that engineers search for.
- Redaction counts per rule go to metrics. A spike, or a drop to zero, after a source change is an alert.
- Customer, Owner, Created By, Last Mod By and Resolved By columns are **never indexed**. The contract has
  no people fields.

---

## 5. Normalisation, per pipeline

Each subsection is the normaliser of one pipeline. The mapping tables follow the Field Mapping List:
**vectorised** fields become sections of the chunk body, **metadata** fields become index fields.
Rows marked *(retrieval)* are not in the Field Mapping List but are kept because the v1 contract and
retrieval ranking use them.

### 5.1 Incidents

Eligible: Status ∈ `Resolved`, `Closed`. API: `/api/odata/businessobject/incidents`, then
`Incidents('{RecId}')/IncidentContainsJournal` for each eligible record.

#### 5.1.1 Field mapping

| Required field | API field | Treatment | Index field / section | Rule |
|---|---|---|---|---|
| Incident ID | `IncidentNumber` | metadata | `record_id` = `INC-{n}`, `record_number` = `"{n}"`, `parent_id` = `ivanti:INC-{n}` | No leading zeros |
| — | `RecId` | metadata | `source_record_id` (v2) | Needed for the journal call |
| Subject | `Subject` | vectorised | `title`; section **Subject** (role `subject`) | Trim, collapse spaces, strip leading `\|`, redact |
| Description | `Symptom` | vectorised | section **Description** (`prose`, role `description`) | Clean (§5.1.3) |
| Resolution | `Resolution` | vectorised | section **Resolution** (role `resolution`) | Strip `(Automatically Closed)`, clean (§5.1.3) |
| Activity history: journal entries with Category = Memo or Timeline | `IncidentContainsJournal` | conditional vectorisation | section **Notes** (`prose`, role `notes`) | Rules in §5.1.2 |
| Activity history: journal entries of type Notes, **except Outgoing** | `IncidentContainsJournal` | conditional vectorisation | section **Notes** | Rules in §5.1.2 |
| Cause Code | `CauseCode` | metadata | `cause_code` (v2) | Skip empty. v1 fallback: appended to `summary` |
| Team | `OwnerTeam` | metadata | `owner_team` | as-is |
| Category | `Category` | metadata | `category` | v1 fallback: `"Category / Subcategory"` (as before) |
| Subcategory | `Subcategory` | metadata | `subcategory` (v2) | |
| Status = closed (+ resolved, expert LLD §14.1) | `Status` | metadata + eligibility | `status` = `resolved` / `closed`; `eligibility` = `incident:{status}` | Any other status: not indexed; removed if indexed (§9.2) |
| Assignment group (expert LLD §6.1) | `OwnerTeam` | metadata | `owner_team` | The same field as Team; the contract has no separate `assignment_group` |
| Work notes (expert LLD §6.1) | `IncidentContainsJournal` | conditional vectorisation | section **Notes** | The journal rows above; no separate work-notes field |
| Attachments | all notes; download link | — | not indexed in v1 | Low priority: v2 via `DownloadAttachmentHandler.ashx?objectid={attachment_id}` |
| *(retrieval)* Priority | `Priority` | metadata | `priority` | `"1"`..`"5"` |
| *(retrieval)* Service | `Service` | metadata | `service` | as-is; also in the embed header |
| *(retrieval)* Created / Last modified | `CreatedDateTime` / `LastModDateTime` | metadata | `created_at` / `updated_at` | UTC ISO-8601 |
| *(retrieval)* Resolved | `ResolvedDateTime` | metadata | `source_resolved_at` (v2); also `Resolved: 2026-09-26` at the end of the Resolution section | Keeps "when was it fixed" answerable |
| — | — | metadata | `summary` | `"P3 Closed incident - Merchandising / JDA Allocation; Brand_002"` |
| — | — | metadata | `url` | `https://{tenant}/Login.aspx?Scope=ObjectWorkspace&CommandId=Search&ObjectType=Incident%23&CommandData=IncidentNumber,%3D,0,{n}` (confirm) |
| — | — | metadata | `breadcrumb` | Name of the first section in the chunk |

Section order: Subject, Description, Resolution, Notes. Short incidents stay one chunk. Long journals
split by entry, never inside one (§6.3). Worked examples of both cases: §6.5.

Customer, Owner, Created By, Last Mod By and Resolved By are never indexed (§4). Incidents age from
`created_at` in retrieval ranking, so it must always be set.

When reading the CSV export instead of the API, the columns map by header name to the same fields
(`Incident Number`, `Subject`, `Resolution`, `Cause Code`, `Owner Team`…). The export has no Symptom or
journal.

#### 5.1.2 Journal filter and status

Journal entries come from `IncidentContainsJournal`, oldest first. An entry is vectorised only if:

| Condition | Kept |
|---|---|
| Category = `Memo` or `Timeline` | yes |
| Type = `Notes` and direction is not `Outgoing` | yes |
| Type = `Notes`, direction `Outgoing` (emails sent to the customer) | **no** |
| System-generated entries (status changes, assignment, SLA timers) | no |
| Any other category or type | no |

Each kept entry is one paragraph, prefixed `[{category}, {date}]`, then cleaned (§5.1.3) and redacted
(§4). Exact category and type values are confirmed against the tenant's journal metadata (§14).

Status: `Resolved → resolved` and `Closed → closed` are indexed. The other values (`Logged`, `Active`,
`Waiting for Customer`, `Waiting for 3rd Party`, `Cancelled`) are read so a record that **leaves**
`Resolved` / `Closed` (reopened) is detected and removed. A move from `Resolved` to `Closed` is an
ordinary update. An unknown status value is logged, and the record is not indexed.

#### 5.1.3 Text cleaning

Applied to Resolution, Description and Notes, in this order:

| Rule | Example (record) | Result |
|---|---|---|
| Strip `(Automatically Closed)` | every closed record | removed |
| Normalise whitespace: CRLF → LF, ≥3 blank lines → 1, trailing spaces | all | — |
| **Receipt block** detection: ≥4 of `SALE`, `Seq:`, `Reg:`, `Store:`, `Total Tender`, `Card:`, `Customer Copy`, address line, price columns within 15 lines | 1708373 (5,751 chars) | Block replaced by `[Receipt removed]`; the narrative ("balance is used in below transaction, sync issue") stays. 5,751 → ~150 chars |
| **Log / code condensation**: a run of ≥5 lines that look machine-generated (shell prompt, `df`/table columns, JSON objects, stack frames, ISO timestamps) | 1711324 (`df -h` output), 1711320 (JSON log) | Kept as a `code` section, condensed: keep the first line and lines with `ERROR\|WARN\|Exception\|failed\|timed out\|denied\|\d+%`; for JSON lines keep `MESSAGE`, `LEVEL`, `APP`, `JOB_NAME`, `error` keys; collapse runs of spaces (column padding) to one; cap at 40 lines; add `[… n lines omitted]` |
| **IFAR parsing**: `I -`/`Issue:`, `F -`/`Found:`, `A -`/`Action:`, `R -`/`Result:` | 1710301, 1710401, 1711402 | One `kv` section with lines `Issue:`, `Found:`, `Action:`, `Result:`. Keeps the structure for the splitter and for the Summary Agent |
| Email signatures / greetings ("Good morning team", "Thank you.", "Regards, …", title lines) | 1710337 | Greeting and signature dropped; the request body kept |
| Boilerplate closures with no content ("Closing due to no response", "Global issue resolved") | 1710328, 1710399 | Kept (they are true resolutions), but flagged `low_content` in the manifest for the eval set |

#### 5.1.4 Example: 1710304 (single chunk)

```json
{
  "chunk_id": "ivanti:INC-1710304#0", "parent_id": "ivanti:INC-1710304", "chunk_index": 0,
  "source_system": "ivanti", "doc_type": "incident",
  "record_id": "INC-1710304", "record_number": "1710304",
  "title": "JDA Allocation Issue",
  "body": "Subject: JDA Allocation Issue\nResolution: PO 4502229286 ended up on auto split report in error due to MIT & BBR running at same time.\nUnits from reserve will need to be sent to the stores.\n\npo's that were on the Auto-split, these did split due to an error on the DC system side. Please look at your bulks to see how much more went to Ecom than should have. If we need to push out from Ecom to stores, please work with [NAME] on making that happen.\nResolved: 2026-09-26",
  "summary": "P3 Closed incident - Merchandising / JDA Allocation / General Issue; Brand_002",
  "breadcrumb": "Subject", "status": "closed", "priority": "3",
  "service": "Merchandising", "category": "JDA Allocation",
  "owner_team": "IT-Merchandising-Allocation-Chicos-Support",
  "created_at": "2026-09-26T11:40:54Z", "updated_at": "2026-09-26T13:24:14Z",
  "related_ids": [], "embedding": [ /* 1024 floats */ ],

  "source_record_id": "{RecId}", "source_resolved_at": "2026-09-26T13:24:14Z",
  "subcategory": "General Issue", "cause_code": null,
  "chunk_role": "subject", "chunk_token_count": 148, "composition_truncated": false,
  "content_hash": "sha256:…", "chunk_hash": "sha256:…", "schema_version": "2",
  "is_current": true, "eligibility": "incident:closed",
  "sanitization_status": "redacted", "sanitization_policy_version": "redact-1",
  "chunking_policy_version": "incident-chunk-1",
  "embedding_model_id": "amazon.titan-embed-text-v2:0", "embedding_model_version": "1024-norm/header-1",
  "pipeline_version": "{git sha}", "ingestion_run_id": "incident:2026-12-09T10:00:00Z",
  "indexed_at": "2026-12-09T10:03:12Z"
}
```

The fields after the blank line are contract v2 (§3.4). Under v1, `category` is
`"JDA Allocation / General Issue"` and the v2 fields are not written.

Embedded text (~150 tokens, well under 600):
`INC-1710304 | JDA Allocation Issue | Subject | Merchandising | JDA Allocation / General Issue` + `\n` + body.
The header always uses `category / subcategory`, under v1 and v2, so vectors do not change when v2 is adopted.

#### 5.1.5 Alert storms and repeats

660 incidents are monitoring alerts with templated subjects. For example, a run of about 17 WUG "Ping"
alerts for SERVER_061…070 over two days all have the same resolution ("device is no longer being used…"), and 36 QuantumMetric
"SFCC-FE-ERROR" alerts.

- **Index every one.** Exact lookup by number must work, and repeat counts are evidence of recurrence.
- Normalise the subject for the embedding header only: collapse `WUG Alert Center: PROD P2 / SERVER_067 / Ping`
  and its variants to one form. The stored `title` stays verbatim.
- Identical embed texts hit the embedding cache (§8), so storms cost no extra Bedrock calls.
- Retrieval caps chunks per `parent_id`, not per template, so a storm can fill the top-k. The fix needs
  a `template_key` field; see §14.

### 5.2 Problems

Eligible: Status ∈ `Known Error`, `Resolved`, `Closed` (expert LLD §14.2), plus the Field Mapping
List's "final RCA uploaded" status if the tenant has it as a distinct value (§14). API:
`/api/odata/businessobject/problems?$filter=ProblemNumber eq {n}` (paged by `LastModDateTime` for
incremental runs), then `Problems('{RecId}')/ProblemContainsTask`.

| Required field | API field | Treatment | Index field / section |
|---|---|---|---|
| Problem No | `ProblemNumber` | metadata | `record_id` = `PRB-{n}`, `record_number`, `parent_id` = `ivanti:PRB-{n}` |
| — | `RecId` | metadata | `source_record_id` (v2) |
| Type | `TypeOfProblem` | metadata | `problem_type` (v2) |
| Team | `OwnerTeam` | metadata | `owner_team` |
| Status – Known Error, Resolved, Closed, final RCA uploaded | `Status` | metadata + eligibility | `status`; `eligibility` = `problem:{status}` |
| **Details** | | | |
| Problem statement | `Subject` | vectorised | `title`; section **Problem statement** (role `problem_statement`) |
| Description | `Description` | vectorised | section **Description** (`prose`, role `description`) |
| Business impact | `BusinessImpact` | vectorised | section **Business impact** (role `business_impact`) |
| Workaround | `Workaround` | vectorised | section **Workaround** (`steps` if numbered, else `prose`; role `workaround`) |
| Affected brands | `Brand_affectedbrandname` (e.g. `Brand_Chicos`) | metadata | `affected_brands` (v2); v1 fallback in `summary` |
| **Root cause analysis** | | | |
| Summary | `RootCause` | vectorised | section **Root cause** (role `root_cause`) |
| Resolution summary | `Resolution` | vectorised | section **Resolution** (role `resolution`) |
| 5 Whys | `Reason` | vectorised | section **5 Whys** (`steps`, one line per why; role `five_whys`) |
| Contributing factors | `ContributingFactor` | vectorised | section **Contributing factors** (role `contributing_factors`) |
| Caused by change | `CausedByChange` | metadata | `caused_by_change` (v2) |
| Change number | `ChangeNumber` | metadata | `related_ids` += `CHG-{n}` (§7) |
| Cause code | `CauseCode` | metadata | `cause_code` (v2); v1 fallback in `summary` |
| **Tasks** (`ProblemContainsTask`) | | | |
| Task ID | Task ID | metadata | `task_ids` (v2) |
| Subject | `Subject` | vectorised | section **Tasks** (`kv`, one line per task: `[{task id}, {team}] {subject}`; role `tasks`) |
| Team assigned to | Team assigned to | metadata | `task_teams` (v2) |
| *(retrieval)* Priority, Service, Category | `Priority`, `Service`, `Category` | metadata | `priority`, `service`, `category` |
| *(retrieval)* Created / Last modified | `CreatedDateTime` / `LastModDateTime` | metadata | `created_at` / `updated_at` |
| *(retrieval)* Known error | Status `Known Error`, or the tenant's Known Error flag | metadata | `known_error` = `true` if either is set, else `false` |
| Symptoms (expert LLD §6.2) | `Description` | vectorised | the **Description** section; Ivanti problems have no separate symptom field |
| Related incidents (expert LLD §6.2) | relationship API | metadata | `related_ids` (§7); the count goes in `summary` |
| — | — | metadata | `summary`: `"P2 problem - Payments; Brand_Chicos; caused by change CHG-4512; 14 linked incidents"` |

Section order: Problem statement, Root cause, Workaround, Resolution, 5 Whys, Contributing factors,
Business impact, Description, Tasks. If a problem splits, chunk 0 carries the root cause and workaround,
which is what engineers usually want. Whole-record expansion reassembles the rest.

### 5.3 Change requests

Eligible: Status ∈ `Implemented`, `Implemented with Issues`; or `Scheduled` once
`ScheduledStartDate ≤ now` (§3.2). API:
`/api/odata/businessobject/Changes?$filter=ChangeNumber eq {n}` (paged by `LastModDateTime` for
incremental runs), then `Changes('{RecId}')/ChangeContainsTask` and
`Changes('{RecId}')/ChangeContainsAttachment`.

| Required field | API field | Treatment | Index field / section |
|---|---|---|---|
| Change ID | `ChangeNumber` | metadata | `record_id` = `CHG-{n}`, `record_number`, `parent_id` = `ivanti:CHG-{n}` |
| — | `RecId` | metadata | `source_record_id` (v2) |
| Status = Implemented, Implemented with issues, Scheduled (window started) | `Status` | metadata + eligibility | `status` (`implemented`, `implemented_with_issues`, `scheduled`); `eligibility` = `change:implemented`, `change:implemented_with_issues` or `change:scheduled_started` |
| Summary | `Subject` | vectorised | `title`; section **Summary** (role `summary`) |
| Description | `Description` | vectorised | section **Description** (role `description`) |
| Impact details | `ImpactDetails` | vectorised | section **Impact** (role `impact`) |
| Distribution center affected | `DistributionCenterAffected` | metadata | `dcs_affected` (v2) |
| Stores affected | `StoreAffected` | metadata | `stores_affected` (v2) |
| Scheduled start date | `ScheduledStartDate` (the list says `ScheduledEndDate`, a typo to confirm, §14) | metadata | `change_window_start` (v2) |
| Scheduled end date | `ScheduledEndDate` | metadata | `change_window_end` (v2) |
| Affected brands | Affected brands | metadata | `affected_brands` (v2); v1 fallback in `summary` |
| Source & target environment | Source & Target environment | metadata | `source_environment`, `target_environment` (v2) |
| **Tasks** (`ChangeContainsTask`) | | | |
| Subject | `Subject` | vectorised | section **Tasks** (`kv`, one line per task: `[{status}, {team}] {subject}`; role `tasks`) |
| Status | `Status` | metadata | `task_statuses` (v2) |
| Team | `team` | metadata | `task_teams` (v2) |
| **RFC information tab** | | | |
| Execution steps | Execution steps | vectorised | section **Execution steps** (`steps`, role `rfc_execution`) |
| Back out plan steps | Back out plan steps | vectorised | section **Backout plan** (`steps`, role `rfc_backout`) |
| Testing results | Testing results | vectorised | section **Testing results** (role `rfc_testing`) |
| **Post-implementation review** (any status; mainly Implemented with issues) | | | |
| Synopsis | Synopsis | vectorised | section **PIR: Synopsis** (role `pir`) |
| Impact to business | Impact to business | vectorised | section **PIR: Business impact** (role `pir`) |
| Root cause | Root Cause | vectorised | section **PIR: Root cause** (role `pir`) |
| Steps to avoid recurrence | Steps to avoid recurrence | vectorised | section **PIR: Steps to avoid recurrence** (`steps`, role `pir`) |
| **Attachments** (`ChangeContainsAttachment`, high priority) | | | |
| Excel files only (`.xlsx`, `.xlsm`, `.xls`) | download link | conditional vectorisation | sections **Attachment: {file} > {sheet}** (`table`, role `attachment`) |
| *(retrieval)* Service, Category, Owner team | `Service`, `Category`, `OwnerTeam` | metadata | `service`, `category`, `owner_team` |
| *(retrieval)* Created / Last modified | `CreatedDateTime` / `LastModDateTime` | metadata | `created_at` / `updated_at` |
| *(retrieval)* Type, risk (risk also in expert LLD §6.3) | `TypeOfChange`, `Risk` | metadata | `summary`: `"Normal change, risk Medium - Warehouse; implemented with issues; Brand_Chicos; 12 stores, 1 DC"`, and the window line in chunk 0 |
| Linked incidents / problems | relationship API | metadata | `related_ids` (§7) |

**Section order:** the change window line first, then Summary, Impact, PIR (when present), Execution
steps, Backout plan, Testing results, Description, Tasks, attachments last. A split change keeps the
window, the summary and the review in chunk 0.

**The change window is written into chunk 0 as text** as well as stored in
`change_window_start` / `change_window_end`. For example:
`Window: 2026-10-04 22:00 → 23:30 UTC (Normal, risk Medium, implemented with issues)`. Under v1,
retrieval filters and decays changes by `updated_at`, so this line is the only place the window is
visible. Under v2, change correlation uses `change_window_start` (§3.4).

**Scheduled changes** are indexed from the moment their window starts, not before (§3.2). Future
changes stay out of the corpus, as the expert LLD asks, and an in-flight change whose status has not
been updated yet can still be correlated with tonight's incidents. When it moves to `Implemented` or
`Implemented with Issues` it is re-indexed (same `parent_id`). When it moves to any other status
(cancelled, rejected) it is removed. Planning questions about future changes ("anything planned on the
WMS tonight?") are left to the optional `itops-changes-scheduled` index the expert LLD suggests (§14).

**Excel attachments**
- Only Excel formats are downloaded and parsed (openpyxl; `xlrd` for `.xls`). Other attachments are not
  downloaded, and their file names are listed in one `kv` line of the Summary section.
- Each visible sheet becomes one `table` section, with the header row repeated in every chunk (§6.3).
  Hidden sheets, empty rows and columns, and formulas (cached values are kept) are dropped.
- At most `XLSX_MAX_ROWS` rows per sheet and `XLSX_MAX_CHUNKS` chunks per attachment (§12). Anything
  beyond is cut, `composition_truncated` is `true`, and the cut is counted in metrics.
- Attachment text is redacted like every other field (§4).

### 5.4 SOPs (Confluence and SharePoint)

The Field Mapping List leaves SOP fields open ("check for fields in the source"). Until that review is
done, the mapping below stands. SOP chunks carry all the standard metadata of §3.4, with
`source_record_id` = page or item id, `eligibility` = `sop:allow_listed` and `chunk_role` = `section`.
Fields found in the source review (owner, page labels, review date, Confluence page properties) are added
as a follow-up (§14).

| Source field | Index field |
|---|---|
| Confluence page id / SharePoint `{siteId}:{itemId}` | `parent_id` = `confluence:{id}` / `sharepoint:{site}:{item}` |
| — | `record_id`, `record_number`: empty |
| Page title | `title` |
| Space name (Confluence) / site + library (SharePoint) | `summary` |
| Heading path | `breadcrumb` = `Title > H2 > H3` |
| Page version (`version.number` / `eTag` version) | `version` |
| Last modified | `updated_at` (drives the stale-SOP warning after 365 days) |
| Created | `created_at` |
| Web URL | `url`, with `#anchor` of the section heading when the source provides one |
| Labels "service:payments" (convention to agree with SOP owners) | `service`; other labels go to `category` |
| — | `status`, `priority`, `owner_team`, `known_error`: empty |

**Parsing to sections**

| Source format | Parser | Notes |
|---|---|---|
| Confluence storage XHTML | HTML → block tree | Drop macros that render navigation (`toc`, `children`, `pagetree`, `recently-updated`), Jira issue macros (keep the issue key as text), user mentions → `[NAME]`. Expand `expand` / `panel` / `info` / `warning` macros to text and keep "WARNING:" prefixes |
| SharePoint modern pages | Graph `canvasLayout` web parts → HTML → block tree | Text and list web parts only |
| SharePoint `.docx` / `.pdf` library documents that **are** the SOP | as in §5.5, but indexed by this pipeline into `itops-sops` | A document in an allow-listed SOP library is a page, not an attachment |

Each heading starts a new `Section`, named by its heading path. Block kinds map to section kinds
(expert LLD §6.4 asks for headings, tables, decision trees, procedures and links):

| Block | Section kind | Role | Rule |
|---|---|---|---|
| Paragraphs | `prose` | `section` | |
| Ordered list, or a list under a heading such as "Steps", "Procedure", "How to" | `steps` | `procedure` | Kept in one chunk whenever it fits (§6.3, procedure preservation) |
| Other unordered lists | `steps` | `section` | |
| Tables | `table` | `table` | Header row repeated in every piece |
| Decision trees: nested If / Yes / No lists, tables with Condition / Then (or Action) columns, Confluence decision-tree or flowchart macros that expose text | `tree` | `decision_tree` | Kept whole if it fits; otherwise split by top-level branch, repeating the question line in each piece |
| `code` / `noformat` macros, `<pre>` | `code` | `section` | |
| Links | inline | — | Anchor text stays in the text. Links to other SOP pages become `[see: {page title}]`. Ticket links become ids (and `related_ids`). Raw URLs are not embedded |
| Diagrams and images inside a page | — | — | Not parsed here; image attachments go to the `sop-attachment` pipeline (§5.5) |

Files attached to a page are not parsed by this pipeline. It queues them for the `sop-attachment`
pipeline (§3.6, §5.5).

### 5.5 SOP attachments (`sop-attachment` pipeline)

Adopted from the expert LLD §15, as a fifth pipeline writing to `itops-sop-attachments`. Each attachment
is its own parent: `parent_id` = `confluence:{pageId}:att:{attId}` or `sharepoint:{site}:{item}:att:{id}`.
The title is `"{page title} – {file name}"`. `doc_type` is `sop`, so retrieval's SOP searches find
attachments without a code change; `chunk_role` tells them apart.

| Format | Extraction | Sections | Role |
|---|---|---|---|
| PDF with a text layer | text with layout; headings from font size | by heading | `attachment_text` |
| PDF with no text layer (scanned) | OCR | by page, then by heading if detected | `attachment_ocr` |
| DOCX | python-docx, headings by style | by heading; lists and tables as in §5.4 | `attachment_text` |
| PPTX | python-pptx: slide title, body text, tables, speaker notes | one section per slide, titled `Slide n: {title}` | `attachment_slide` |
| XLSX | openpyxl, as for change attachments (§5.3) | one `table` section per visible sheet | `attachment_table` |
| PNG, JPEG, TIFF (screenshots, scanned forms) | OCR | one section per image | `attachment_ocr` |
| Anything else | — | not indexed; counted in metrics | — |

**OCR.** Amazon Textract (`DetectDocumentText`; the asynchronous API for multi-page PDFs). Textract is
chosen over Azure Document Intelligence because everything else runs in AWS, and documents then stay in
the same account and region. Rules:
- Keep lines with confidence ≥ `OCR_MIN_CONFIDENCE` (80). Store the mean as `ocr_confidence`.
- Drop the attachment (counted, not an error) if fewer than `ATTACHMENT_MIN_CHARS` (200) characters
  survive. Most architecture diagrams and photos end up here: OCR turns them into scattered labels that
  match many queries and answer none. Indexing diagrams properly needs a captioning model and is a later
  phase.
- OCR text is redacted like any other text (§4). Screenshots often contain names, emails and ids.

**Limits.** `ATTACHMENT_MAX_BYTES` (50 MB) and `ATTACHMENT_MAX_CHUNKS` (100) per file. Anything cut sets
`composition_truncated`. The original file is kept in the raw landing, so nothing is lost (rule 9).

**Updates and deletes** follow the parent page: a new attachment version replaces the old chunks, and a
removed page or attachment is removed through the queue (§3.6).

### 5.6 Metadata enrichment

Adopted from the expert LLD §7. Runs after redaction, on the redacted text and fields, in every
pipeline. It is **deterministic** (dictionaries and regular expressions, no LLM), so the same input
always gives the same output, as chunk and embedding determinism require (rule 4).

| Output field | Source | Method |
|---|---|---|
| `application_names` | title, body, service, category | Dictionary of applications with their aliases (`config/applications.yaml`: `JDA`, `OMS`, `MAO` / `Manhattan Active Omni`, `Sterling`, `WMS`, `POS`…), whole-word and case-insensitive. Each match is written as its canonical name |
| `system_names` | title, body | Regex: server names (`SERVER_\d+`, the tenant's host naming pattern), store ids (`[A-Z]{3} \d{3,4}`, as in `LFT 0994`), environment ids, brand codes (`Brand_\w+`) |
| `keywords` | title, body | Other dictionary terms such as monitoring tools, ControlM job names and error codes. At most 10, ranked by frequency in the record |
| `related_ids` | as §7 | Ticket ids. This replaces the expert LLD's separate "tickets" entity list |

- The application dictionary is owned by the ITOps team and versioned. Its version is part of
  `chunking_policy_version`, so a change can be re-applied by re-processing from the parent store (§3.6).
- Enrichment writes metadata only. It does not change the body, so the embedding is not affected
  (§6.1).
- Precision matters more than recall: a wrong `application_names` value sends a filter or a boost to the
  wrong application. New dictionary entries are reviewed against a sample of 100 records before release.

---

## 6. Chunking (≤ 600 tokens)

### 6.1 What the 600 tokens measure

The cap applies to the **embedded text**. That is the header plus the chunk body, exactly as sent to Titan,
and it is the same composition retrieval assumes (`README.md`: `record_id | title | breadcrumb | service | category` + body):

```
embed_text = header + "\n" + body
header     = " | ".join(non-empty(record_id, title_for_header, breadcrumb, service, category))
```

| Budget | Tokens | Rule |
|---|---|---|
| Hard cap per chunk (`MAX_CHUNK_TOKENS`) | **600** | Never exceeded; verified against Titan's own count (§6.2) |
| Header cap (`MAX_HEADER_TOKENS`) | 80 | Truncate `title_for_header`, then `category`, on a word boundary. The stored `title` is never truncated |
| Body cap | 600 − actual header tokens (≥ 520) | Computed per record |
| Target body size (`TARGET_BODY_TOKENS`) | 400 | Splits aim here; leaves room for overlap and counter error |
| Minimum body (`MIN_BODY_TOKENS`) | 150 (expert LLD §8.2; was 80) | Applies only to pieces **produced by a split**: a smaller tail merges into the previous chunk if the result fits the cap. A record that is short to begin with stays one short chunk; most incidents are under 150 tokens and are never padded or merged with other records |
| Overlap (`OVERLAP_TOKENS`) | 60 | Only between consecutive chunks of the **same prose section**; counts toward the cap |

The stored `body` is the chunk text without the header. Retrieval shows the metadata separately, so
repeating it in `body` would waste the agents' context.

**Header composition: kept as is.** The expert LLD §9.2 proposes `title / doc type / service / keywords`
instead. This design keeps `record_id | title | breadcrumb | service | category` for three reasons:
- `breadcrumb` is what tells the model which part of a long SOP a chunk is (`Failover > Verify`). Dropping
  it makes the chunks of one runbook embed alike.
- Doc type adds nothing a filter does not already do better.
- Enrichment keywords in the embedding would put the same dictionary terms into thousands of vectors
  and pull unrelated records together. They are searched lexically instead (§3.4).

The header is also part of the retrieval contract (`infra/opensearch/README.md`,
`docs/project-context.md`), and changing it means re-embedding every index.

### 6.2 Counting tokens

Titan Text Embeddings V2 does not publish its tokenizer, and chars ÷ 4 undercounts dense text. Log lines,
UUIDs, hex ids and JSON run at about 2–2.5 chars per token.

1. **Estimate** with a BPE proxy: `tiktoken` `cl100k_base` × 1.10 safety factor (`TOKEN_SAFETY_FACTOR`).
   The splitter uses this for every decision.
2. **Verify** with Titan's own count. The `InvokeModel` response includes `inputTextTokenCount`, and it is
   recorded for every chunk.
3. If Titan reports more than 600, re-split that chunk with `TARGET_BODY_TOKENS × 0.8` and embed again
   (at most 2 rounds, then DLQ). The rate of re-splits is a metric. If it stays above 0.5%, raise the
   safety factor.

### 6.3 Algorithm

```
chunk(record):
  header = build_header(record)                         # ≤ 80 tokens
  body_cap = 600 - tokens(header)
  if tokens(render(all sections)) <= body_cap:          # fast path: ~99.9% of incidents
      return [one chunk, breadcrumb = primary section]
  units = []
  for section in record.sections:                       # 1. never mix split rules across sections
      units += split_section(section, TARGET_BODY_TOKENS)
  chunks = pack(units, body_cap)                        # 2. greedy merge of whole units in order
  chunks = merge_small_tail(chunks, MIN_BODY_TOKENS, body_cap)
  for each chunk: assert tokens(header + body) <= 600   # 3. hard check (estimate)
  return chunks with chunk_index 0..n-1
```

`split_section` is recursive and kind-aware. Each level is tried only if the previous level leaves a
piece over the target:

| Kind | Level 1 | Level 2 | Level 3 | Context carried into every piece |
|---|---|---|---|---|
| `prose` | paragraphs | sentences | words (hard cut) | `[{section name}]` label line; 60-token overlap with the previous piece |
| `steps` | whole steps (never cut a step) | sub-steps | sentences inside one step | Section label + `(steps 4–9 of 15)`; numbering preserved as in the source |
| `table` | row groups (table sections, e.g. a sub-heading row) | single rows | cells (`col: value` lines) | Header row repeated in every piece (expert LLD §8.5) |
| `tree` | top-level branches | sub-branches | sentences inside one node | The question or condition line of the branch, repeated in every piece |
| `code` | blank-line blocks | lines | characters (last resort, marked `[cut]`) | Section label; no overlap |
| `kv` | lines | — | value truncation with `…` | Section label |

`pack` fills each chunk with whole units up to `body_cap`. It never moves a unit forward past a section
boundary when doing so would leave the previous chunk under `MIN_BODY_TOKENS`. A chunk's `breadcrumb` is
the section of its first unit. SOPs use the full heading path (`Runbook: restart pgbouncer > Steps`).

**Procedure preservation** (expert LLD §8.4). A `steps` or `tree` section with role `procedure` or
`decision_tree` is placed in a chunk **as a whole** whenever it fits `body_cap`. If the current chunk
has no room left, the procedure starts a new chunk rather than being split across the boundary, even
if that leaves the previous chunk short. Only a procedure longer than `body_cap` is split, and then
only between steps. Only a single step longer than `body_cap` is split inside the step. (The LLD's
wording, "not split unless a single step exceeds 600 tokens", cannot hold for a 20-step procedure of
1,200 tokens. This is the closest rule that respects the cap.)

### 6.4 Worked outcomes on the export's outliers

| Record | Raw size | After cleaning (§5.1.3) | Chunks |
|---|---|---|---|
| 1708373 MCOA issue (receipt pasted in) | 5,751 chars | ~40 tokens of narrative + `[Receipt removed]` | 1 |
| 1711320 GCP preview-sync alert (JSON log) | 2,597 chars | narrative + condensed log (`MESSAGE`, `LEVEL`, `APP`, `JOB_NAME`) ≈ 180 tokens | 1 |
| 1711324 WUG disk > 90% (`df -h` output) | 1,719 chars (column padding tokenises densely) | "cleared the old logs" + `df` table with padding collapsed ≈ 250 tokens | 1 |
| 1711227 WMS download job (meeting transcript) | 2,019 chars | names redacted, ≈ 520 tokens of prose | 1–2 (paragraph split, 60-token overlap) |
| Typical SOP, 3,000 words, 6 headings | ~4,000 tokens | — | ~10–12, one heading path each |
| Change with long implementation + backout plans | ~1,500 tokens | — | ~4 (window, summary and PIR in chunk 0; RFC steps split by whole steps) |

### 6.5 Worked examples: from record to chunks to search

These examples show the rules of §6.1–§6.3 end to end, in plain terms. The records are **illustrative**:
not taken from the export. Token counts are approximate.

**The idea in plain words.** Think of each record being copied onto index cards (chunks) that the
search system can read.

- A card holds at most **600 tokens**. A token is a piece of a word, so that is about 450 words, or one
  typed page.
- Every card starts with a short **label** of about 30 tokens (the embed header, §6.1): ticket number,
  title, which part of the ticket the card holds (`breadcrumb`), service and category. That leaves about
  **570 tokens** for content.
- The parts of an incident are always copied in the same order: Subject, Description, Resolution, then
  journal notes, oldest first (§5.1.1).
- Each finished card gets its own **meaning fingerprint** (the embedding, §8). This is the only point in
  ingestion where the semantic model is used. Deciding where to cut uses no embeddings, only the record's
  structure and token counts.

The card-filling rules (§6.3):

1. If the whole record fits on one card, it is **one card**.
2. Otherwise the first card gets Subject, Description and Resolution: what happened and how it was fixed.
3. Journal notes are grouped into pieces of about 400 tokens (`TARGET_BODY_TOKENS`), cut **only between
   notes**. A piece moves to the next card whole; it is never squeezed onto a card that is too full.
4. Each new piece of notes **repeats the last ~60 tokens** of the previous one (`OVERLAP_TOKENS`), so a
   card read on its own still has the thread of the story. The repeat counts toward the 600.
5. A single note that is bigger than a card is cleaned first (§5.1.3). If it is still too big, it is cut
   at sentence ends, never mid-sentence.
6. A leftover piece under 150 tokens (`MIN_BODY_TOKENS`) is merged into the card before it, if they fit
   together.

When a search finds **any** card of a record, retrieval fetches **all** its cards in order (whole-record
expansion, §6.6). The agents always see the full record.

#### 6.5.1 Incident that fits in one chunk

**INC-1712101, "Printer at store LFT 0994 not printing receipts"**

| Part | Content (short) | Tokens |
|---|---|---|
| Subject | Printer at store LFT 0994 not printing receipts | 15 |
| Description | Store reports receipt printer on register 2 prints blank paper | 60 |
| Resolution | Replaced paper roll (was loaded upside down); test print OK | 80 |
| Note 1 | Called store, asked them to check paper roll | 30 |
| Note 2 | Store confirmed roll was upside down | 25 |
| Note 3 | Test receipt printed fine, closing ticket | 35 |
| **Body total** | | **245** |

245 + 30 header = 275 ≤ 600, so the fast path applies: **one chunk**, with all three notes in it.

```
chunk #0 of 1
Header: INC-1712101 | Printer at store LFT 0994 not printing receipts | Subject | Store Systems | Printers
Body:
  Subject: Printer at store LFT 0994 not printing receipts
  Description: Store reports receipt printer on register 2 prints blank paper
  Resolution: Replaced paper roll (was loaded upside down); test print OK
  Notes:
   [Notes, 2026-11-18 09:10] Called store, asked them to check paper roll
   [Notes, 2026-11-18 09:25] Store confirmed roll was upside down
   [Notes, 2026-11-18 09:40] Test receipt printed fine, closing ticket
```

One Titan call, one vector. In the export about 999 of every 1,000 incidents look like this (§2.1).

#### 6.5.2 Incident whose journal crosses the limit

**INC-1712044, "WMS download job failed – stores not receiving allocations"**. An overnight warehouse job
failed, and the team wrote 12 journal notes over the morning. Outgoing emails to stores were already
dropped by the journal filter (§5.1.2).

| Part | Kind | Tokens |
|---|---|---|
| Subject | prose | 15 |
| Description (`Symptom`) | prose | 120 |
| Resolution (IFAR → labelled lines) | kv | 150 |
| Notes 1–12 (40–120 each) | prose | 900 |
| **Body total** | | **1,185** |

The body cap is 600 − 30 = **570**. The body is 1,185, so the record is split.

**Units.** Subject, Description and Resolution each fit, so each is one unit. Notes (900) are over the
400 target, so they are cut between notes into three pieces:

| Piece | Notes | Own tokens | + overlap | Total |
|---|---|---|---|---|
| A | 1–5 | 400 | — | 400 |
| B | 6–9 | 330 | 60 (end of note 5) | 390 |
| C | 10–12 | 200 | 60 (end of note 9) | 260 |

**Packing into chunks**, in order:

| Chunk | Content | Body tokens | Why it ends here |
|---|---|---|---|
| `#0` | Subject + Description + Resolution | 285 | Adding piece A would make 685 > 570 |
| `#1` | Notes piece A (notes 1–5) | 400 | Adding piece B would make 790 |
| `#2` | Notes piece B (notes 6–9) | 390 | Adding piece C would make 650 |
| `#3` | Notes piece C (notes 10–12) | 260 | End of record; ≥ 150, so no tail merge |

```
chunk #0   Header: INC-1712044 | WMS download job failed… | Subject | Warehouse | WMS / Batch Jobs
  Subject: WMS download job failed – stores not receiving allocations
  Description: Stores in the East region report no allocation files received this morning…
  Resolution:
  Issue: Overnight WMS download job ended in error at 02:10
  Found: SFTP connection to the DC host refused; partner certificate expired
  Action: Certificate renewed with vendor, job re-run manually
  Result: Files delivered to 212 stores by 08:45
  Resolved: 2026-11-18

chunk #1   Header: INC-1712044 | WMS download job failed… | Notes | Warehouse | WMS / Batch Jobs
  [Notes]
  [Memo, 2026-11-18 03:05] ControlM shows job WMS_DL_ALLOC ended NOTOK…
  [Notes, 2026-11-18 03:20] Re-ran job, same error…
  … notes 3–5

chunk #2   Header: (same, breadcrumb "Notes")
  [Notes]
  …re-ran a second time, same SFTP connection error.            ← overlap from note 5
  [Notes, 2026-11-18 05:10] Network team: firewall rules unchanged…
  [Notes, 2026-11-18 06:40] Vendor: certificate rotation missed our host…
  … up to note 9

chunk #3   Header: (same, breadcrumb "Notes")
  [Notes]
  …vendor will issue a new certificate.                         ← overlap from note 9
  [Notes, 2026-11-18 07:55] New certificate installed on the DC host…
  [Timeline, 2026-11-18 08:45] Files confirmed at 212 stores, closing
```

Every chunk is under the cap and no note was cut. Four Titan calls give four vectors. All four chunks
share `parent_id = ivanti:INC-1712044` and the same metadata, and have `chunk_index` 0–3 and
`chunk_role` `subject`, `notes`, `notes`, `notes`.

**How search uses the four vectors**

| Engineer asks | Best match | Why | What the agents get |
|---|---|---|---|
| "Stores didn't get their allocations this morning, overnight WMS feed looks stuck" | `#0` | Symptom and fix; "feed looks stuck" ≈ "job failed" with no shared words (semantic) | All 4 chunks, in order |
| "What did the vendor say about the certificate?" | `#2` | The vendor note has its own vector. Squeezed into one 1,185-token vector, it would be diluted by everything else | All 4 chunks, in order |

#### 6.5.3 Incident with one note bigger than a chunk

Someone pastes a **2,000-token log** into a single journal note.

1. **Cleaning first** (§5.1.3, log condensation): keep the first line and lines with `ERROR`, `WARN`,
   `failed`, `timed out` and so on, at most `LOG_MAX_LINES` (40), and add `[… 180 lines omitted]`.
   Most pasted logs shrink to well under one chunk here, and the chunk gets
   `composition_truncated = true`.
2. **If it is still over the target**, it is a `code` unit and is split by blank-line blocks, then by
   lines (§6.3). Ordinary prose notes are split at sentence ends. The pieces go on consecutive chunks
   with the breadcrumb "Notes".
3. **Nothing is lost.** The full original note stays in the raw landing and the parent repository
   (§3.6).

#### 6.5.4 SOP that crosses the limit

**Confluence page "WMS download job recovery"**

| Section (heading path) | Kind / role | Tokens |
|---|---|---|
| Overview | prose / `section` | 160 |
| Prerequisites | steps / `section` | 90 |
| Procedure: restart the download job (15 steps) | steps / `procedure` | 780 |
| If the job fails again | tree / `decision_tree` | 240 |
| Escalation contacts | table / `table` | 180 |
| **Total** | | **1,450** |

The header is about 30 tokens, so the body cap is about 570.

**Units.** Overview, Prerequisites, the decision tree and the table each fit, so each is one unit. The
procedure (780) is over the cap, so procedure preservation (§6.3) allows a split **only between steps**:
steps 1–8 (about 410 tokens) and steps 9–15 (about 370). Each piece is labelled, e.g. `Procedure:
restart the download job (steps 9–15 of 15)`, and keeps the original step numbers.

**Packing**

| Chunk | Breadcrumb (in the header) | Content | Tokens | Why it ends here |
|---|---|---|---|---|
| `#0` | WMS download job recovery > Overview | Overview + Prerequisites | 250 | Steps 1–8 would make 660 |
| `#1` | … > Procedure: restart the download job | Steps 1–8 | 410 | Steps 9–15 would make 780 |
| `#2` | … > Procedure: restart the download job | Steps 9–15 | 370 | The decision tree would make 610 |
| `#3` | … > If the job fails again | Decision tree + escalation table | 420 | End of page |

The decision tree stays whole. Had it not fitted, it would be split by top-level branch, with its
question line repeated in each piece.

Four vectors, each with its own breadcrumb in the header:

```
"WMS download job recovery | WMS download job recovery > Overview | Warehouse | WMS\n…"                 → v0
"WMS download job recovery | … > Procedure: restart the download job | Warehouse | WMS\n(steps 1–8)…"  → v1
"WMS download job recovery | … > Procedure: restart the download job | Warehouse | WMS\n(steps 9–15)…" → v2
"WMS download job recovery | … > If the job fails again | Warehouse | WMS\n…"                           → v3
```

| Engineer asks | Best match | Why |
|---|---|---|
| "How do I restart the WMS allocation download?" | `#1` | "restart … download" plus the Procedure breadcrumb |
| "I restarted it and it failed again, what now?" | `#3` | "failed again" ≈ "If the job fails again". Lexical alone would favour the restart steps, which repeat "restart" |
| "Who do I call if the WMS job is still down?" | `#3` | The escalation table, header row kept |

Whole-record expansion sends all four chunks in order, so the engineer gets the full procedure, not half
of it. The breadcrumb in the header is also why §6.1 keeps it: without it, the chunks of one runbook
would embed much more alike.

#### 6.5.5 Summary

| Question | Answer |
|---|---|
| Is the semantic model used to decide where to cut? | No. Cuts follow sections, notes, paragraphs, steps, branches and table rows, within the 400 target and 600 cap |
| When is it used? | Once per finished chunk: header (with breadcrumb) + body → one vector (§8) |
| Do long journals always fit? | Not on one chunk, but every chunk always fits: notes are spread over several chunks, whole notes kept together, with a short overlap |
| Does a reader lose context when only one chunk matches? | No. Retrieval fetches every chunk of the record, in order (§6.6) |

### 6.6 Fit with retrieval

- **Whole-record expansion** (`retrieval/context.py`) refetches every chunk of a matched record and sends
  them in order. Small chunks give precise matching without losing context.
- **Chunk cap per record.** `max_chunks_per_record` is 200, so about 120,000 tokens at 600 per chunk. A
  record over 200 chunks is truncated at fetch time. The sop pipeline logs any parent over 150 chunks;
  split those SOPs into child pages.
- **Per-chunk body limit.** `MAX_BODY_CHARS` (3,500) truncates single chunks shown to the Support Agent.
  600 tokens is about 2,400 chars, so nothing is cut.
- **Section 4.8 of `docs/low-level-design.md`** previously described ingestion chunks of up to 15,000
  tokens. It now points to this document.

---

## 7. Linking (`related_ids`)

`find_related_records` matches `related_ids` in both directions, so each record stores only its own
**outgoing** links. That keeps linking inside each pipeline: the incident pipeline writes the links of
incidents, the problem pipeline those of problems, and so on. No pipeline updates another's documents.

| Source of link | Produces | Priority |
|---|---|---|
| Ivanti relationship API (incident ↔ problem, problem ↔ change, incident ↔ change, parent / child incident) | `PRB-…`, `CHG-…`, `INC-…` | Primary; the only source of PRB / CHG links in this data (0 in text) |
| "Duplicate Incident of NNNNNNN" in Subject or Resolution | `INC-NNNNNNN` | 45 in export |
| Other 7-digit incident numbers with a cue ("incident", "inc", "per Incident:", "parent inc", "ticket") | `INC-…` | 94 records |
| Problem `ChangeNumber` field (with `CausedByChange`) | `CHG-…` on the problem | Primary for problem → change. The link is written whether or not `CausedByChange` is true; the flag is kept separately in `caused_by_change` |
| `PRB-n`, `problem #n`, `CHG-n`, `change n` / `CR n` / `RFC n` in text, including journal notes, PIR and task subjects | `PRB-…`, `CHG-…` | Parsed with the shared `extract_refs` rules |

- Canonicalise with the shared Ivanti module (no leading zeros, upper case). Drop self-references. De-duplicate and sort.
- A link to a record not (yet) in the index is kept. Retrieval tolerates dangling ids, and the target
  appears once its own pipeline ingests it. Pipelines therefore need no run order.
- A relationship added in Ivanti may not change either record's `LastModDateTime`. Each Ivanti pipeline
  runs a nightly sweep of the relationships of its own type and re-indexes the parents whose
  `related_ids` changed (§10).
- The `sop` pipeline has no relationship API. It only extracts ticket ids written in the page text.
- The 88 "linked to the problem ticket" incidents with no id need the relationship API. Until it is wired,
  they cannot be linked, and this is tracked in §14.

---

## 8. Embedding

| Setting | Value | Must match retrieval |
|---|---|---|
| Model | `amazon.titan-embed-text-v2:0` | yes (`ITOPS_EMBEDDING_MODEL`) |
| Dimensions | 1024 | yes (index template, §3.5) |
| `normalize` | `true` | yes (`cosinesimil`) |
| Input | `embed_text` (§6.1), ≤ 600 tokens | composition must match the README |

These settings are the same in all five pipelines and are not overridable per pipeline.

- **Cache:** key `sha256(model + dims + embed_text)` → vector in S3 or DynamoDB, shared by all pipelines.
  The same hash is stored on the chunk as `chunk_hash` (§3.4).
  Alert storms and repeated resolutions are embedded once. Only changed chunks are re-embedded on
  incremental runs.
- **Throughput:** a bounded worker pool per pipeline (`EMBED_CONCURRENCY`, §12), so a backfill in one
  pipeline cannot use up the Bedrock quota the others need. Retry `ThrottlingException` and 5xx with
  exponential backoff and jitter (max 6 attempts), then that pipeline's DLQ. A full backfill of the
  3,362 incidents is about 3,400 calls. Fewer go out after cache hits.
- Record `inputTextTokenCount` per chunk (verification in §6.2, and cost reporting).
- Changing the model or the header composition means re-embedding everything, so treat it as a full
  rebuild (§9.3).

---

## 9. Indexing

All five pipelines use the same `index.py`. Each writes only to its own write alias (`itops-incidents`,
`itops-problems`, `itops-changes`, `itops-sops`, `itops-sop-attachments`; §3.5), and only documents of its
own `doc_type`.

### 9.1 Write path

1. For each changed parent, build all chunks. Compare `content_hash` with the manifest and skip unchanged parents.
2. `_bulk` index actions with `_id = chunk_id` (`{parent_id}#{chunk_index}`), in batches of ≤ 5 MB or 500 actions.
3. **Remove stale chunks.** If the record now has fewer chunks, run
   `delete_by_query {parent_id: X, chunk_index >= new_count}`.
4. Update the manifest (`parent_id → content_hash, chunk_count, indexed_at`) only after the bulk response has no item errors.
5. Partial bulk failures: retry the failed items. A parent whose chunks did not all index is retried as a unit next run.

**OpenSearch Serverless vector collections** reject custom `_id`s (see `scripts/load_index.py`). There,
each changed parent is replaced by `delete_by_query {parent_id}` and then an insert. Searchers can see a
parent briefly missing (about 10 s) during the swap, which is acceptable for this workload.

### 9.2 Deletes

| Pipeline | Event | Action |
|---|---|---|
| incident, problem, change | Ivanti record deleted or merged | remove `{parent_id, doc_type}` |
| incident, problem, change | Record **leaves its eligible status** (incident reopened; problem moved back from final RCA; change cancelled or rejected) | remove `{parent_id, doc_type}` |
| sop | Confluence page deleted, archived or moved out of an indexed space | remove `{parent_id, doc_type}` |
| sop | SharePoint Graph delta reports `deleted` | remove `{parent_id, doc_type}` |
| sop-attachment | Attachment deleted, or its page removed (via the queue, §3.6) | remove `{parent_id, doc_type}` |
| each | Index retention period ends (per index, §14) | remove by `updated_at` range; applies only if a retention is agreed |
| each | Weekly reconciliation | List all **eligible** source ids of the pipeline's type and compare with the distinct `parent_id`s in the index **for that `doc_type`**. Remove orphans and re-queue missing parents |

"Remove" depends on the contract:
- **v1:** `delete_by_query {parent_id, doc_type}` straight away.
- **v2:** `update_by_query` sets `is_current: false` in the same run, and retrieval stops returning the
  record at once (it filters `is_current: true`). A daily cleanup hard-deletes chunks that have been
  `is_current: false` for 7 days. That keeps a short window to undo a wrong removal, such as a bad
  status mapping, without re-embedding. A record that becomes eligible again is simply re-indexed with
  `is_current: true`.

Every delete goes to the pipeline's own index and carries its `doc_type` as a filter. A bug in one
pipeline cannot remove another pipeline's documents.

### 9.3 Rebuilds (blue/green, per index)

With one index per doc type (§3.5), a rebuild is always per pipeline. No `_reindex` copy of other types
is needed.

**Single-pipeline rebuild**: needed when that pipeline's normaliser, cleaning, enrichment or chunk
settings change, or its HNSW settings or shard count change.

1. Create `itops-{type}-v{n+1}` from the index template.
2. Run the pipeline in rebuild mode (`ingest run --pipeline X --rebuild --target-index …`). It loads from
   the parent repository (§3.6), or from the raw landing if the normaliser changed. No API calls are made.
3. Validate: the index count against the manifest, exact-id spot checks, then the golden set
   (`eval/golden_set.yaml`) over the alias with the new member in place of the old.
4. In one `_aliases` call: move the pipeline's write alias, and swap the old index for the new one in the
   `itops-knowledge` read alias. The retrieval service needs no change.
5. Keep the old index for 7 days for rollback (the reverse `_aliases` call).

**Full rebuild**: needed when the template's shared fields, the embedding model or the embed-text
composition change. Run the single-pipeline rebuild for all five in parallel, and make the swap a
single `_aliases` call covering all five, after all five have passed. Mixed-model vectors in one alias
would give meaningless k-NN scores, so a model change is never swapped index by index.

While a rebuild is open, that pipeline's scheduled incremental runs write to both the old and the new
index, so the new one is not stale at the swap.

Serverless has no aliases. There the rebuild targets a new collection or index name and the service
config (the comma-separated index list, §3.5) is switched.

---

## 10. Scheduling and incremental sync

Each pipeline has its own schedule and watermark. The three Ivanti pipelines start 5 minutes apart so
they do not hit the tenant's rate limit together.

| Pipeline | Incremental run | Watermark (key) | Lag target | Nightly link sweep (§7) | Weekly reconciliation (§9.2) |
|---|---|---|---|---|---|
| incident | every 15 min, at :00 | max `LastModDateTime` seen, minus 5 min overlap (`incident:ivanti`) | < 30 min | 01:00 UTC | Sun 03:00 UTC |
| problem | every 15 min, at :05 | same (`problem:ivanti`) | < 30 min | 01:30 UTC | Sun 03:30 UTC |
| change | every 15 min, at :10; window-start sweep hourly at :40 (§3.2) | same (`change:ivanti`); sweep key `change:window_start` | < 30 min; scheduled changes < 1 h after window start | 02:00 UTC | Sun 04:00 UTC |
| sop | hourly, at :20 | Confluence CQL `lastmodified` (`sop:confluence`); Graph delta token (`sop:sharepoint`) | < 2 h | — | Sun 04:30 UTC |
| sop-attachment | hourly, at :50 (after `sop`) | position in the attachment queue (`sop-attachment:queue`) | < 3 h (OCR jobs can take minutes) | — | Sun 05:00 UTC |

Link-only changes in Ivanti reach the index within 24 h through the nightly sweep.

- Watermarks and delta tokens are stored in DynamoDB (`state.py`) under the pipeline's key. A run only
  advances its own watermark, and only after its batch is fully indexed.
- A failed or slow run delays only that pipeline. The next scheduled start is skipped while the lock is held.
- **Backfill** is run per pipeline (`ingest backfill --pipeline X --from … --to …`) and does not pause
  the others. The Ivanti pipelines backfill by `CreatedDateTime` month windows, newest first, so recent
  records (the ones ranked highest) are searchable first. The current export covers only 2026-09-01 →
  2026-10-06; agree the backfill depth per pipeline (proposal: incident 24 months; problem and change
  all open plus 36 months; sop everything in the allow-listed spaces and sites).
- Closed incidents do not change after closure plus the reopen window. Incremental runs mostly carry new and active records.

---

## 11. Validation and quality

Every chunk is validated before embedding. A failure sends the parent to that pipeline's DLQ with a
reason and the rest of the batch continues. The checks below are shared; the "per-type" parts of them
are the `extra_checks` of each pipeline (§3.2).

| Check | Rule |
|---|---|
| Token cap | `tokens(header + body) ≤ 600` by estimate; Titan count ≤ 600 after embedding |
| Required fields | `chunk_id, parent_id, chunk_index, source_system, doc_type, title, body` non-empty; `record_id` + `record_number` for Ivanti types. Under v2 also: `source_record_id`, `chunk_role`, `chunk_hash`, `content_hash`, `eligibility`, every governance field (§3.4); `change_window_start` for changes |
| Eligibility | The record's status matches its pipeline's eligibility rule (§3.2). Ineligible records never reach the chunker; this check guards against a normaliser bug |
| Id format | `record_id` matches `^(INC\|PRB\|CHG)-[1-9]\d*$`; `chunk_id == f"{parent_id}#{chunk_index}"`; `chunk_index` contiguous from 0 |
| Enums | `status` in the per-type list from the shared Ivanti module; `priority` in `"1"`..`"5"`; `doc_type`, `source_system`, `chunk_role`, `eligibility`, `sanitization_status` in contract values |
| Vectorised vs metadata | No metadata-only field value is rendered into the body, except the change window line and the task labels, which are added on purpose (§5.2, §5.3) |
| Dates | ISO-8601 UTC; `created_at ≤ updated_at`; not in the future (+5 min skew) |
| Mapping | Document validates against the strict mapping. Unknown fields fail locally, before OpenSearch rejects the whole bulk item |
| Redaction | Post-redaction scan for emails, card-like numbers (Luhn) and `Person_` tokens. Any hit fails the chunk |
| Content | Body has ≥ 3 words after cleaning. Records whose only content is boilerplate are flagged, not dropped |
| Corrupted content (expert LLD §9.3) | Text is valid UTF-8 after extraction; replacement characters (`�`) and control characters are under 1% of the body; OCR text has `ocr_confidence` ≥ `OCR_MIN_CONFIDENCE`. A failure sends the parent to the DLQ |

**Metrics** (CloudWatch, per run, with a `pipeline` dimension and a `source` dimension for `sop`):
- records read, changed, skipped and failed
- chunks per record (p50, p99, max)
- token distribution, re-split count
- redactions per rule
- embedding cache hit rate, Bedrock throttles
- bulk errors, DLQ depth
- watermark lag
- attachments: files by format, OCR pages, OCR mean confidence, files dropped under `ATTACHMENT_MIN_CHARS`, Textract cost
- enrichment: records with at least one `application_names` value, per pipeline (a drop means a dictionary or text change)
- index size and document count per index (shard sizing, §3.5)

Search latency, recall and precision (expert LLD §16) are measured on the retrieval side: latency in the
service's logs, recall and precision by `eval/run_eval.py` on the golden set after every rebuild.

**Alarms** (one set per pipeline, so an alarm names the pipeline that is failing):
- DLQ > 0 for 2 runs
- watermark lag > 1 h for incident, problem and change; > 3 h for sop; > 6 h for sop-attachment
- no successful run in 3 scheduled intervals
- re-split rate > 0.5%
- redaction count for any rule drops to 0 where its baseline is > 0

**Post-load verification** (each rebuild, and daily on a sample):
1. Per pipeline: exact lookup of 20 random parents of its type returns all their chunks in order. For
   sop, the lookup is by `parent_id`.
2. Per pipeline: the index count for its `doc_type` equals the sum of `chunk_count` in its manifest.
3. Across pipelines: `find_related` on 10 problems returns their linked incidents.
4. Run `uv run python eval/run_eval.py` against the new index and compare with the last run's scores.

---

## 12. Configuration

Settings are either **global** (one value for all five pipelines, because retrieval or the contract
depends on it) or **per pipeline** (a default that a pipeline can override as `{PIPELINE}_{SETTING}`,
for example `SOP_TARGET_BODY_TOKENS`).

| Setting | Scope | Default | Notes |
|---|---|---|---|
| `MAX_CHUNK_TOKENS` | global | 600 | Hard cap (header + body) |
| `MAX_HEADER_TOKENS` | global | 80 | Part of the embed-text composition |
| `TOKEN_SAFETY_FACTOR` | global | 1.10 | Multiplies the BPE proxy count |
| `EMBED_MODEL` / `EMBED_DIMENSIONS` | global | `amazon.titan-embed-text-v2:0` / 1024 | Must equal retrieval settings |
| `INDEX_ALIAS` | global | `itops-knowledge` | Read alias over all five indexes |
| `INDEX_TEMPLATE` | global | `infra/opensearch/index-template.json` | One template for every index (§3.5) |
| `WRITE_ALIAS` | per pipeline | `itops-incidents`, `itops-problems`, `itops-changes`, `itops-sops`, `itops-sop-attachments` | |
| `INDEX_SHARDS` / `INDEX_REPLICAS` | per pipeline | 1 / 1 | Raise primaries by rebuild once an index nears 30 GB |
| `HNSW_M` / `HNSW_EF_CONSTRUCTION` / `EF_SEARCH` | per pipeline | 24 / 128 / 100 (engine `lucene`) | Benchmark on the golden set (§14) |
| `PARENT_STORE_PREFIX` | global | `s3://{bucket}/parents/` | §3.6 |
| `BULK_MAX_BYTES` / `BULK_MAX_ACTIONS` | global | 5 MB / 500 | |
| `TARGET_BODY_TOKENS` | per pipeline | 400 | |
| `MIN_BODY_TOKENS` | per pipeline | 150 | Split tails only (§6.1) |
| `OVERLAP_TOKENS` | per pipeline | 60 | Prose only |
| `LOG_MAX_LINES` | per pipeline | 40 | Log / code condensation |
| `XLSX_MAX_ROWS` / `XLSX_MAX_CHUNKS` | change only | 2,000 rows per sheet / 40 chunks per attachment | Excel attachments (§5.3); keeps a record under the retrieval cap of 200 chunks |
| `ATTACHMENTS_ENABLED` | change only (incident in v2) | change `true` | Excel attachment download and parsing |
| `JOURNAL_CATEGORIES` / `JOURNAL_EXCLUDE_DIRECTIONS` | incident only | `Memo, Timeline` / `Outgoing` | Journal filter (§5.1.2) |
| `ELIGIBLE_STATUSES` | per Ivanti pipeline | incident `Resolved, Closed`; problem `Known Error, Resolved, Closed` (+ the final-RCA value); change `Implemented, Implemented with Issues`, and `Scheduled` once the window has started | §3.2. Changing it is a reconciliation, not a code change |
| `ATTACHMENT_FORMATS` | sop-attachment | `pdf, docx, pptx, xlsx, png, jpeg, tiff` | §5.5 |
| `OCR_ENGINE` / `OCR_MIN_CONFIDENCE` | sop-attachment | `textract` / 80 | §5.5 |
| `ATTACHMENT_MIN_CHARS` / `ATTACHMENT_MAX_BYTES` / `ATTACHMENT_MAX_CHUNKS` | sop-attachment | 200 / 50 MB / 100 | §5.5 |
| `ENRICH_DICTIONARY` | global | `config/applications.yaml` (versioned) | §5.6 |
| `EMBED_CONCURRENCY` | per pipeline | incident 8; problem 4; change 4; sop 6; sop-attachment 2 | The sum (24) must stay under the Bedrock account quota |
| `IVANTI_MAX_REQUESTS_PER_MIN` | per pipeline (Ivanti ones) | a third of the tenant limit each | Confirm the tenant limit with the Ivanti admin |
| `SYNC_INTERVAL_MIN` | per pipeline | incident 15; problem 15; change 15; sop 60; sop-attachment 60 | §10 |
| `ENABLED` | per pipeline | `true` | Switches one pipeline's schedule off without a deploy |
| `CONFLUENCE_SPACES`, `SHAREPOINT_SITES` | sop only | — | Allow-lists; nothing is indexed by default |

All per-pipeline chunk settings start at the same defaults. Change one only with eval evidence for that
doc type, and treat the change as a single-pipeline rebuild (§9.3).

Secrets (Ivanti API key, Confluence token, Graph client secret) are stored in AWS Secrets Manager. Each
pipeline has its own task role and can read only the secrets of its own sources: the three Ivanti
pipelines the Ivanti key, the sop and sop-attachment pipelines the Confluence token and Graph secret.
Every role also has Bedrock `InvokeModel` on the Titan model, `es:ESHttp*` (or `aoss:*` data access)
on **its own index** and alias, and S3 and DynamoDB access limited to its own raw prefix, parent-store
prefix and state keys, plus the shared embedding cache. The sop-attachment role also has Textract.

---

## 13. Testing

| Layer | Tests |
|---|---|
| Normalisers | Golden fixtures per type: the records quoted in this doc (1710304, 1710301 IFAR, 1708373 receipt, 1711320 JSON log, 1711324 `df`, 1711227 transcript, 1710306 duplicate-of) → expected `CanonicalRecord`. API fixtures per type with every Field Mapping List field: each vectorised field lands in its section, each metadata field in its index field and nowhere in the body |
| Eligibility and journal filter | Each status in and out of the eligible set; a record leaving it is removed. Journal: Memo, Timeline and inbound Notes kept; Outgoing and system entries dropped |
| Excel attachments | Multi-sheet, hidden sheet, formulas, merged headers, over `XLSX_MAX_ROWS`; non-Excel attachments not downloaded |
| SOP attachments and OCR | One fixture per format; a scanned PDF and a screenshot through a fake OCR client; a diagram under `ATTACHMENT_MIN_CHARS` is dropped; PII in OCR text is redacted |
| Enrichment | Dictionary and regex cases per field; same input gives the same output; no enrichment value is written into the body |
| SOP structure | Procedures kept whole when they fit; a procedure over the cap splits only between steps; decision trees keep the question line in each piece |
| Index layout | All five indexes created from the template have identical mappings; a lexical query over the alias with `dfs_query_then_fetch` ranks the same as over one combined index on a fixture set; an alias swap for one pipeline leaves the others untouched |
| Redaction | Existing rule cases from `prepare_sample_data.py` plus a regression corpus. Assert no PII patterns survive and that store and server identifiers are kept |
| Chunker | Property tests: for random sections of every kind, every chunk ≤ 600 (estimate), no empty chunks, concatenating bodies without overlap reproduces the cleaned text, steps never cut mid-step, table headers repeated |
| Token counter | Calibration test against recorded Titan `inputTextTokenCount` values: the proxy × factor must be ≥ Titan's count for ≥ 99.5% of samples |
| Linking | `extract_refs` cases; relationship API fixtures → expected `related_ids` |
| Contract | Every produced document validates against the index template. The retrieval repo's `tests/test_index_contract.py` keeps model and template in sync |
| Pipeline specs | For each of the five `PipelineSpec`s: run it over its fixtures with fake connectors and assert the documents produced, the index written to, the watermark written and the state keys used (all prefixed with its name) |
| Isolation | With all five loaded locally: a rebuild, a reconciliation and a forced failure of one pipeline leave the other indexes, watermarks and manifests unchanged |
| End to end | Local OpenSearch (docker): run all five pipelines over fixtures, then run the retrieval service's `get_records`, `find_related` (a problem → its incidents, across pipelines) and a hybrid search over them |

---

## 14. Open items and proposed contract changes

| # | Item | Owner | Impact if not done |
|---|---|---|---|
| 1 | Confirm the incident API returns `Symptom` and that `IncidentContainsJournal` returns category, type and direction per entry (§5.1) | Ingestion + Ivanti admin | Journal filter cannot tell Outgoing from inbound notes |
| 2 | Confirm the API names of the fields the Field Mapping List gives only as labels: change Affected brands, Source & Target environment, RFC tab (Execution steps, Back out plan steps, Testing results), PIR (Synopsis, Impact to business, Root Cause, Steps to avoid recurrence); task Team / Task ID; relationship objects (§5.2, §5.3) | Ivanti admin | Those sections stay empty |
| 3 | **Adopt contract v2** (§3.4): index template replacing `index-mapping.json`, `models.py`, `tests/test_index_contract.py`, `is_current` filter, change correlation on `change_window_start`, enrichment fields in the lexical query, `dfs_query_then_fetch`. Replaces the earlier `implemented_at` proposal | Both teams | Metadata fields from the Field Mapping List and the expert LLD cannot be written; changes correlate on last-modified time |
| 3a | Field Mapping List gives `ScheduledEndDate` for **both** scheduled start and end. Assumed a typo: start = `ScheduledStartDate` | Field Mapping List owner | Wrong change window |
| 3b | Problem eligibility: the Field Mapping List says "final RCA uploaded", the expert LLD says Known Error / Resolved / Closed. This draft indexes the union. Confirm, and give the exact status value for "final RCA uploaded" | Product owner + Ivanti admin | Problems without a final RCA may be indexed, or good ones missed |
| 3c | Are Affected brands and Source & Target environment change-level or task-level fields? Assumed change-level | Field Mapping List owner | Wrong aggregation |
| 3d | `known_error` is now derived from status `Known Error` (or the tenant's flag). Confirm the status name | Ivanti admin | Known-error filter matches nothing |
| 3e | Only resolved and closed incidents are indexed: open and in-progress incidents cannot be looked up by number. Confirm this is intended | Product owner | "What's happening on INC-123 now?" returns not found |
| 3f | SOP fields: run the source review the Field Mapping List asks for (§5.4) | Ingestion + SOP owners | SOPs carry only the generic fields |
| 3g | Incident attachments (low priority) and non-Excel change attachments: scope for v2 | Product owner | — |
| 4 | **Contract change (proposed): `template_key`** (keyword: normalised alert subject). Retrieval would cap results per template so alert storms do not fill the top-k | Both teams | 36 identical QuantumMetric alerts can crowd out other evidence |
| 5 | Agree backfill depth (§10) | Product owner | — |
| 6 | Agree the SOP label convention for `service` (§5.4) | SOP owners | SOPs only match services through their text |
| 7 | Calibrate `TOKEN_SAFETY_FACTOR` on 1,000 real chunks (§6.2) | Ingestion | Possible re-split churn |
| 8 | Publish the Ivanti conventions module (ids, statuses, `extract_refs`) as a shared package used by both repos | Both teams | Rules drift between ingestion and retrieval |
| 9 | Timezone of the export's `Created On` / `Last Mod On` (assumed tenant local, converted to UTC) | Ivanti admin | Off-by-hours filters |
| 10 | Confirm the Ivanti tenant API rate limit and the Bedrock Titan quota, to set the per-pipeline budgets (§12) | Ivanti admin + Ingestion | Three Ivanti pipelines may throttle each other |
| 11 | Change eligibility: the Field Mapping List indexes all `Scheduled` changes, the expert LLD none. This draft indexes a scheduled change once its window starts (§3.2). Agree, and decide whether the separate `itops-changes-scheduled` index for planning questions is wanted | Product owner + expert | In-flight changes missed (expert rule) or future changes in the corpus (FML rule) |
| 12 | Benchmark HNSW settings (lucene, m 24, ef_construction 128, ef_search 100) against the current faiss settings on the golden set, and confirm the vector score scale so `min_vector_score` still means cosine ≥ 0.4 (§3.5) | Ingestion + retrieval | Silent change in which results pass the relevance gate |
| 13 | Check that `hybrid` queries (retrieval `pipeline` mode) accept `dfs_query_then_fetch`; if not, `rrf` mode stays the default (§3.5) | Retrieval | Per-index BM25 skew in pipeline mode |
| 14 | Retention period per index (expert LLD decision 7). Proposal: none for Ivanti and SOP indexes; attachments follow their page | Product owner | Unbounded growth (small at this scale) |
| 15 | Approve OCR with Amazon Textract, its cost, and the rule that diagrams with little text are not indexed (§5.5) | Product owner + security | Scanned SOPs stay unsearchable |
| 16 | Own and seed the application dictionary for enrichment (`config/applications.yaml`, §5.6); this is the expert LLD's "finalize metadata taxonomy" | ITOps team | `application_names` empty; no gain over body text |
| 17 | The expert LLD's p95 search latency target (< 2 s) is a retrieval-service target. Agree whether it includes query embedding and rerank | Retrieval | Untestable target |

---

## 15. Review record: expert LLD v2.0

The *OpenSearch Hybrid Search Knowledge Platform LLD v2.0* was reviewed against this design on
2026-12-10. **Adopted**: taken as proposed. **Adapted**: the intent is taken but the detail changed, with
the reason. **Not adopted**: kept as before, with the reason. Fields and rules from the Field Mapping List
stay authoritative for Ivanti source fields. The expert LLD's normalisation lists (§6) are mapped onto
them, not added beside them.

| LLD § | Proposal | Outcome | Where / why |
|---|---|---|---|
| 2.1, 13 | Hybrid search: BM25 + vector + RRF, k = 60 | **Adopted** (already the retrieval default) | Retrieval `hybrid_mode=rrf`, `rrf_k=60` |
| 2.2 | No loss of source content; ≤ 600 tokens; deterministic chunks; traceability | **Adapted** | Rule 9: content is cleaned on purpose (receipts, outgoing emails, OCR noise) but never lost: raw landing + parent repository keep it, and cuts are flagged. All other points already hold |
| 2.3 | Millions of chunks; incremental indexing; re-index without re-extraction; independent scaling | **Adopted** | Parent repository (§3.6), per-index rebuild (§9.3) |
| 3.2, 3.3 | Five indexes behind the `itops-knowledge` alias | **Adopted**, with conditions | §3.5: one shared template, same vector settings, `dfs_query_then_fetch` for BM25, retrieval keeps `doc_type` filters. This reverses the single-index answer given earlier: the attachment index, per-type rebuilds and retention tip the balance once those conditions are met |
| 3.3 | "Reduced HNSW graph skew" as a benefit | **Partly** | Filtered k-NN on a small type is faster in its own index; recall is already protected by efficient filtering. Not a reason on its own |
| 4 | Parent document repository in S3 | **Adopted** | §3.6; holds **redacted** records, keyed `parents/{doc_type}/{parent_id}/…` |
| 5 | Common pipeline pattern per type | **Adopted** (already the design) | §3 |
| 6.1–6.3 | Normalisation field lists | **Adapted** | Mapped onto the Field Mapping List: work notes → journal, assignment group → `owner_team`, symptoms → problem description, related incidents → `related_ids`, risk → summary and window line (§5) |
| 6.4 | SOP headings, tables, decision trees, procedures, links | **Adopted** | §5.4: `tree` kind, procedure role, link rules |
| 7 | Metadata enrichment: applications, systems, keywords, brand, environment… | **Adapted** | §5.6: deterministic, not LLM. `application_names`, `system_names`, `keywords` added; the rest map to existing fields; `entity_names` folded into `keywords` |
| 8.2 | Target 400 / min 150 / max 600 / overlap 60 | **Adopted** (min was 80) | §6.1; min applies to split tails only |
| 8.3–8.5 | Semantic boundaries; procedure preservation; table splitting with headers | **Adopted** | §6.3; procedure rule reworded so it can always respect the 600 cap |
| 9.1 | Titan Embed V2, 1024 | **Adopted** (unchanged) | §8 |
| 9.2 | Embedding input: title / doc type / service / keywords + content | **Not adopted** | §6.1: keeps breadcrumb (needed for SOP sections), avoids keyword stuffing; the header is a retrieval contract |
| 9.3 | Reject > 600, empty, corrupted | **Adopted** | §11: corrupted-content check added |
| 10 | HNSW lucene, m 24, ef_construction 128, ef_search 100 | **Adopted as a starting point** | §3.5; benchmark and score-scale check first (§14 item 12) |
| 11 | Document model: `document_type`, `title_text`, `chunk_text`, `chunk_sequence`, generic `metadata {}` | **Not adopted** | Renames break the retrieval contract for no gain, and the Field Mapping List uses yet other names (§3.4 maps them). A generic `metadata` object conflicts with `dynamic: strict` and cannot be filtered reliably; typed fields are used instead. The model also lacks `record_id`, `status`, dates and `related_ids`, which exact lookup, filters and `find_related` need |
| 12 | Lexical fields: `title_text`, `chunk_text`, `keywords` (keyword type) | **Not adopted as is** | Keeps `record_id^6, title^3, service^2.5, category^2, summary^2, breadcrumb^2, body` and adds the enrichment fields (§3.4). A plain `keyword` field only matches the exact stored value, case included, so enrichment fields use a lowercase normalizer |
| 14.1 | Incidents: Resolved, Closed | **Adopted** (FML said Closed only) | §3.2 |
| 14.2 | Problems: Closed, Known Error, Resolved | **Adopted**, plus FML's final-RCA status | §3.2; decision open (§14 item 3b) |
| 14.3 | Changes: Implemented, Implemented with Issues; no future scheduled changes | **Adapted** | Scheduled changes become eligible when their window starts, so in-flight changes still correlate with incidents (§3.2; §14 item 11) |
| 15 | Attachments incl. PPTX, XLSX, images, OCR (Textract or Azure DI) | **Adopted** for SOP attachments | §5.5: Textract (all-AWS); diagrams with little text are not indexed; OCR text is redacted. Incident attachments stay out of scope |
| 16 | Operational metrics incl. latency, recall, precision | **Adopted** | §11; latency, recall and precision are measured on the retrieval side |
| 17 | Shards 2 / 1 / 1 / 4 / 2, 30–50 GB per shard | **Not adopted** | §3.5: about 7 GB in total at 1 M chunks; start at 1 primary per index |
| — | Not covered by the LLD | Kept from this design | Redaction (§4), eligibility removal and deletes (§9.2), incremental sync and watermarks (§10), linking (§7), the retrieval contract, OpenSearch Serverless |
