---
title: 'Consistent query routing and clarification across ticket types and phrasings'
type: 'bugfix'
created: '2026-12-15'
status: 'done'
route: 'dispatch'
review_loop_iteration: 0
baseline_commit: 'b49e99a2192b2107d53b2c1dc4490f0441bd1276'
context: []
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** The same question routes differently depending on the ticket type and the exact words. "CR"/"CHG"/"change request" are regex intent words but "incident" is not, so CR questions skip the classifier while incident questions go to it. A lone ticket number ("1710304") is not recognised. The Support Agent can ask for clarification on turn 1 before searching anything. A named ticket that is not in the index gets a vague "couldn't produce an answer". Clarification stops can't be explained from the log.

**Approach:** Record-type words become a record-type hint (search filter), never an intent. Any question with a ticket ref and no cue/time phrase takes the rules route as a lookup. A lone number counts as a ticket. The Support Agent must search before it may ask. A named ticket that isn't found is reported plainly. Every clarification stop is logged with its source and reason.

**Decision (2026-12-15, user):** Keep the AD-21 shortcut — a question without a ticket ref that matches exactly one regex pattern and names a subject stays on the rules route (no classifier call). Only record-type words leave the patterns.

## Boundaries & Constraints

**Always:** Regex keeps the exact signals (ids, numbers, priorities, statuses, explicit time windows, acronym expansions); classifier failure or kill switch → search proceeds (AD-21). One clarification round only (existing `clarification_reply` behaviour unchanged). Tests stay offline (`tests/fakes.py`). Record the AD-21 amendment in `architecture.md` and `.memlog.md`.

**Never:** No classifier schema/prompt change, no UI change, no index/mapping change, no eval paraphrase set, no sample CR loading. Do not edit `docs/low-level-design.md` (the user has uncommitted edits there). Keep the regex too-short ask (`< 2` words of 3+ letters, no refs) as is. Keep the handoff guard's replacement of a question naming unretrieved records (options would no longer fit), but log why.

## I/O & Edge-Case Matrix

| Scenario | Input | Expected |
|---|---|---|
| Lone number | `1710304`, `summarise 1710304` | `record_numbers=["1710304"]`, rules/refs-lookup |
| Number inside a sentence | `PO 4502229286 stuck`, `error 503` | not a ticket ref |
| CR vs incident, same words | `what happened in CR 71862` / `what happened in incident 1710304` | both rules, reason `refs`, intent lookup |
| Cue still wins | `INC-10234 is back again` | llm, cue:again |
| No number, type word | `CR for Greencastle DC` / `incident for Greencastle DC` | same route as each other; `record_types` = [change] / [incident] |
| Ask before search | agent's first turn is handoff with clarification, no tool run, no ids | handoff rejected once with "search first"; loop continues |
| Ask after search | same, after a search tool ran | accepted as today |
| Named id missing | `CR 71862`, not in index | response starts "CHG-71862 isn't in the knowledge base." |

</frozen-after-approval>

## Code Map

- `src/itops_agent/retrieval/ivanti.py` -- `extract_refs`, `ref_spans`, `_BARE_RE`: add lone-number rule (5–9 digits; question is only the number + `LOOKUP_WORDS`). Lives in the analyzer since it needs `LOOKUP_WORDS`; keep `extract_refs` semantics for tool args.
- `src/itops_agent/retrieval/query_analyzer.py` -- `INTENT_PATTERNS` (drop `\bcrs?\b|chg|change requests?` from CHANGE_CORRELATION; keep `what changed`, `deploy`, `changes on/to/for`, `rollback`, `maintenance window`); new record-type detection → `QueryAnalysis.record_types`; `_doc_types_for`/`doc_types_for_intents` + `merge_classification` fold record types in; `route_intent` adds reason `refs` after cue/time checks; `_is_refs_lookup` unchanged.
- `src/itops_agent/models.py` -- `QueryAnalysis.record_types: list[DocType]` (internal model; not the index contract).
- `src/itops_agent/agents/support_agent.py` -- `run` loop: reject a clarification handoff once when no work tool has run and nothing was seeded; `_accept_handoff`: log `clarification_replaced` with reason (`unknown_ids` + ids / `too_long`).
- `src/itops_agent/agents/personas.py` -- SUPPORT_AGENT instructions: "search before asking".
- `src/itops_agent/orchestrator.py` -- missing named refs → prefix line; `clarification` log on regex and llm stops (source, reason).
- Tests: `tests/test_intent_route.py` (parametrized matrix, eval-case test), `tests/test_retrieval.py` (`test_intent_detection`, refs), `tests/test_orchestrator.py`; helpers `ScriptedLLM`, `build`, `HANDOFF`, `SEARCH` in `tests/test_intent_classifier.py`.
- `eval/intent_set.yaml` -- route expectations for any changed case.

## Tasks & Acceptance

**Execution:**
- [x] `ivanti.py` / `query_analyzer.py` / `models.py` -- lone number, record types, pattern change, `refs` route -- consistent routing.
- [x] `support_agent.py` / `personas.py` -- search-before-ask, replaced-question log.
- [x] `orchestrator.py` -- not-found line, clarification logs.
- [x] tests + `eval/intent_set.yaml` -- matrix rows above, paraphrase test (CR/incident/problem variants of 6 phrasings take the same route), update changed expectations.
- [x] `architecture.md`, `.memlog.md` -- AD-21 amendment.

**Acceptance Criteria:**
- Given any question with a ticket ref and no cue/time phrase, when routed, then the route is `rules` whatever the ticket type and extra words.
- Given the Support Agent asks before any search with no ticket fetched, when the handoff arrives, then it is rejected once and the agent searches.
- Given any needs_clarification response, when it is returned, then a `clarification` log line has `source` and `reason`.

## Implementation Notes

## Spec Change Log

## Review Triage Log

- "Not in the knowledge base" claimed when the lookup errored (backend down) — **medium**, confirmed: `KnowledgeTools.execute` returns a tool error, the store stays empty and `_missing_refs_line` reports the ticket as absent. Patch: only refs a successful lookup reported missing ("Not found in the index" note).
- "problem record" is still a ROOT_CAUSE intent word — **medium**, confirmed: "what happened in problem record 5120" → root_cause, unlike CR/incident; violates the frozen "never an intent". Patch: drop it from the pattern.
- "change 71862" gets no record type while "problem 5120" does — **low**, confirmed. Patch: `change` before a ticket number counts.
- "problem" + any digit ("had a problem 3 times") → PROBLEM — **low**, confirmed. Patch: 3–9 digit number, same as refs.
- `lone_numbers` stricter than `_is_refs_lookup` ("what's 1710304", "check 1710304" missed) — **low**, confirmed. Patch: ignore words under 3 letters; add check/find/look/lookup to `LOOKUP_WORDS`.
- Record types lost in the classifier merge path are untested — **low**, gap confirmed by the verification layer. Patch: merge test.
- Not-found line: bare-number found, plural, refused/blocked untested — **low**, gap confirmed. Patch: tests.
- Clarification log: `no_match` source untested; classifier reason `classifier` says nothing — **low**, confirmed. Patch: test; log the route reason in the understand step.
- `doc_types_for_intents` first docstring sentence now misleading — **low**, confirmed. Patch: docstring.
- `record_numbers` comment `("#10234")` — **low**, values are stored without `#`. Patch: comment.
- Rejected ask on the last iteration loses the question — **low**, rejected: reaching the last iteration with no work tool needs five `pause_turn`s in a row (a turn without tool use ends the loop); the fix adds a guard.
- Second early ask accepted / prompt says "never" — **low**, rejected: deliberate single rejection prevents a loop; prompt being stricter than the code is harmless.
- `searched` counts a failed tool call — **low**, rejected: rare, and the agent still saw the tool's error.
- Record types narrow recall for unnumbered questions — **low**, rejected: `filters.doc_types` reaches only the agent's hints and the Opus-down `_direct_search` fallback; the agent's own tools pick their doc types.
- "Acme Inc" / "CR/LF" read as record types — **low**, rejected: rare in IT-ops questions; fix adds context rules.
- "RFC 7231" parsed as CHG-7231 — **low**, pre-existing in `ivanti._SHORT_RE`; deferred.
- Lone number dropped when another ref is present ("1710304 #3301") — **low**, rejected: unusual input; fix adds a branch.
- New out-of-scope path for unnumbered CR questions (rules intent now general) — **low**, rejected: needs the classifier to call a CR question out of scope, which its prompt forbids ("any … ticket … question is in scope").
- Not-found line also on clarification / not-found-after-reply answers — **false**: the matrix says the response starts with it; the support-agent clarification body already differs from `clarification_question` whenever sources exist.
- Refs route keeps HOW_TO/CHANGE_CORRELATION instead of forcing lookup — **false**: every refs-route question pre-fetches the named tickets (`_seed`), `_intent` already turns troubleshoot/general into lookup, and the matrix rows hold; forcing lookup would drop the SOP filter from "how do I close CR 71862".
- `extract_refs` ignores lone numbers (ivanti.py untouched) — **false**: the Code Map placed the rule in the analyzer; tool args already accept digits via `parse_one`.
- Diff omits `docs/` and the spec — **false**: `docs/` holds only the user's own uncommitted work; the spec is withheld from blind layers by design.

## Verification

**Commands:**
- `uv run pytest` -- all pass
- `uv run ruff check src tests && uv run mypy src` -- clean
- `uv run python eval/run_intent_eval.py` route checks -- all pass (Bedrock checks may be skipped)
