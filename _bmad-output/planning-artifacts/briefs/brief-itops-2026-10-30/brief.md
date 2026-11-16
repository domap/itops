---
title: Agentic IT Ops Assistant
status: draft
created: 2026-10-30
updated: 2026-10-30
author: Pramodh
mode: headless-fast-path
---

# Product Brief: Agentic IT Ops Assistant

## Executive Summary

Support Engineers lose a large share of every incident to *searching*: digging through Ivanti Neurons for ITSM for similar incidents, guessing which problem record holds the known error, checking whether a recent change request touched the failing service, and hunting for the right SOP across two wikis (Confluence and SharePoint) that rarely agree. The knowledge exists — it is just scattered, inconsistently written, and slow to find under pressure.

The Agentic IT Ops Assistant is a question-answering agent for L1–L3 Support Engineers. An engineer asks a question in plain language ("users can't log in to the payroll portal since 9am — anything similar?", "what's the SOP to rotate the Kafka TLS cert?", "what changed on the orders database this week?"). Two persona- and skill-based agents built on Claude (via Amazon Bedrock) share the work. The **Support Agent** acts as a senior L2/L3 on-call engineer: it uses its skills (ticket lookup, incident triage, change correlation, SOP lookup, knowledge search) to query an Amazon OpenSearch index of Ivanti incidents, problems and change requests plus Confluence and SharePoint SOPs. It then hands a triage brief to the **Summary Agent**, which acts as an answer writer and produces a concise, cited answer. A code Orchestrator coordinates them and returns the response. Every factual statement links back to the record or SOP section it came from; a deterministic Grounding Verifier rejects answers that cite things the search did not return.

Why now: Claude models on Bedrock now support native citations over search-result blocks, OpenSearch supports hybrid lexical + vector retrieval, and a separate ingestion pipeline already loads the data into an OpenSearch index. The missing piece is a retrieval and answer layer engineers can trust enough to act on during an outage.

## The Problem

- **Search is slow and keyword-brittle.** ITSM search matches exact words; an engineer typing "login failure" misses incidents written as "SSO 401 errors".
- **Knowledge is split.** Fixes live in incident resolution notes, root causes in problem records, risk in change requests, and procedures in two separate wikis.
- **SOPs drift.** Old and new versions coexist; engineers follow stale procedures.
- **Generic chatbots are dangerous here.** A model that invents a ticket number or a CLI flag during a P1 costs more than no answer. Trust requires citations and an honest "I couldn't find that".
- **Cost of status quo** [ASSUMPTION]: 15–30 minutes of search per non-trivial ticket, longer MTTR on recurring incidents, and repeated escalations to L3 for already-solved problems.

## The Solution

A conversational assistant (API + CLI first; chat front-ends later) that:

1. Understands the ask — pulls out Ivanti ticket references ("incident 10234", "INC-10234", "CR 3301", "#10234"), time windows, priority, status, and intent (lookup, troubleshoot, how-to, root cause, change correlation, status).
2. Searches the right sources with the right method — exact ID lookup, hybrid keyword + semantic search, filtered by source, type, status, known-error flag and date — and widens the search progressively when nothing is found.
3. Answers in a fixed, scannable shape: summary, recommended steps from SOPs, related incidents/problems/changes, sources, and confidence & gaps.
4. Proves every claim with citations and refuses to state what the evidence does not support.

## What Makes This Different

- **Grounding is enforced, not requested.** Native Claude citations plus a deterministic verifier that checks citation coverage and every ticket ID in the answer against what retrieval returned.
- **ITSM-aware retrieval.** Purpose-built tools per record type and intent rather than one generic vector search.
- **Honest failure.** "Insufficient evidence" with the closest sources is a first-class outcome.
- The moat is execution and data integration, not a proprietary model.

## Who This Serves

- **Primary — Support Engineers (L1–L3):** need a fast, trustworthy starting point during triage; success = less time searching, fewer escalations.
- **Secondary — Incident/Problem Managers:** spot recurring incidents and known errors faster.
- **Secondary — Change Managers:** see changes correlated with a disruption.
- **Platform team:** operates the assistant service and evaluation; a separate data team runs the ingestion pipeline that fills the index.

## Success Criteria

- Median time-to-first-useful-answer < 15 s (p95) [ASSUMPTION].
- ≥ 95% of factual sentences carry a citation; 0 hallucinated ticket IDs in evaluation.
- ≥ 70% thumbs-up rate from engineers after 60 days [ASSUMPTION].
- Measurable MTTR reduction on recurring incident categories [ASSUMPTION: baseline to be measured].

## Scope

**In (v1):** retrieval only. Hybrid search over an existing OpenSearch index of Ivanti Neurons for ITSM records (incidents, problems, change requests) and Confluence/SharePoint SOPs; Support Agent + Summary Agent + Grounding Verifier; REST API and CLI; PII/secret redaction; structured logs, feedback capture, offline evaluation harness.

**Out (v1):** ingestion of any kind (connectors, chunking, embedding, indexing), document-level security / access groups and CI (configuration item) filtering — not needed for now, can be added later as an index field plus a search filter; taking actions in Ivanti (creating/updating tickets, running remediation), a chat UI (Slack/Teams), automatic ticket triage, real-time event/alert ingestion, multi-language content.

**Out of scope / external dependency:** a separate ingestion pipeline owns the source connectors (Ivanti, Confluence, SharePoint), chunking, embedding and indexing. This service reads the index it produces through the index contract in `infra/opensearch/index-mapping.json`. Query-time embeddings must use the same model and dimensions as the pipeline (`amazon.titan-embed-text-v2:0`, 1024-d, normalized).

## Vision

In 2–3 years the assistant becomes the support team's operational memory: it drafts incident updates, proposes linked problem records, flags risky changes before approval, and — with human approval gates — executes well-understood SOP steps. The trust earned in v1 through strict grounding is what makes those later, action-taking capabilities acceptable.
