# Index contract

This service does **not** ingest data. A separate ingestion pipeline loads Ivanti records
(incidents, problems, change requests) and Confluence / SharePoint SOPs into the
`itops-knowledge` index. Retrieval depends on the fields and conventions below, so both
pipelines must agree on them. `tests/test_index_contract.py` fails if the mapping and the
`KnowledgeDocument` model drift apart.

| Field | Type | Contract |
|---|---|---|
| `chunk_id` | keyword | Unique per chunk; also the OpenSearch `_id` |
| `parent_id` | keyword | Same for every chunk of one record or page, e.g. `ivanti:INC-10234`, `confluence:98765` |
| `chunk_index` | integer | 0-based position of the chunk within the record or page |
| `source_system` | keyword | `ivanti` \| `confluence` \| `sharepoint` |
| `doc_type` | keyword | `incident` \| `problem` \| `change` \| `sop` |
| `record_id` | keyword | Canonical Ivanti id: `INC-<IncidentNumber>`, `PRB-<ProblemNumber>`, `CHG-<ChangeNumber>`, without leading zeros (`INC-10234`). Empty for SOPs |
| `record_number` | keyword | Raw Ivanti number as a string (`"10234"`), so "#10234" works without a type |
| `title` | text | Ivanti Subject / SOP title, repeated on every chunk |
| `body` | text | Chunk text: description, resolution, notes, or SOP section |
| `summary` | text | Optional short summary (e.g. Ivanti Subject, Confluence space) |
| `breadcrumb` | text | SOP section path (`Runbook > Failover > Verify`) or ticket section (`Resolution`) |
| `url` | keyword (not indexed) | Deep link to the Ivanti record or the page |
| `status` | keyword | Ivanti status, lower-case, spaces → `_` (`Waiting for Customer` → `waiting_for_customer`). Must match the lists in `src/itops_agent/retrieval/ivanti.py` |
| `priority` | keyword | `"1"`..`"5"` |
| `service` | text + `.raw` | Ivanti Service (the application or business service) |
| `category` | text + `.raw` | Ivanti Category / Subcategory |
| `owner_team` | keyword | Ivanti Owner Team |
| `known_error` | boolean | `true` for problems flagged as known errors |
| `version` | keyword | SOP page version, optional |
| `created_at`, `updated_at` | date | ISO-8601. `updated_at` drives "last N days" filters and the stale-SOP warning |
| `related_ids` | keyword[] | Canonical ids of linked records from Ivanti relationships (incident ↔ problem ↔ change) |
| `embedding` | knn_vector(1024) | `amazon.titan-embed-text-v2:0`, normalised, computed over `record_id | title | breadcrumb | service | category` + body. Query embeddings use the same model, so changing the model means re-indexing |

Not used today: configuration items (CIs) and document-level access groups. Both can be added
later as new fields plus a filter in `retrieval/search.py`.

Files:
- `index-mapping.json`: index settings and mapping (faiss HNSW, cosine similarity, IT synonyms).
- `hybrid-search-pipeline.json`: only needed when `ITOPS_HYBRID_MODE=pipeline`. Create it with
  `PUT /_search/pipeline/itops-hybrid-pipeline`.
