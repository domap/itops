---
title: 'Deterministic-first intent gate, owned by the Support Agent'
type: 'refactor'
created: '2026-11-08'
status: 'done'
route: 'dispatch'
review_loop_iteration: 0
baseline_commit: 'NO_VCS'
context:
  - '{project-root}/_bmad-output/implementation-artifacts/spec-llm-intent-classifier.md'
  - '{project-root}/_bmad-output/planning-artifacts/architecture/architecture-itops-2026-10-30/architecture.md'
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** The intent classifier (spec-llm-intent-classifier, done) calls the LLM on almost every question, even literal ones the regex already understands, and it runs from the Orchestrator rather than the agent that plans the searches.

**Approach:** Add a deterministic gate. The regex decides literal questions; only non-literal ones go to the LLM. Move the gate and the classifier into the Support Agent as its first "understand" step, before its Opus tool loop. The Support Agent returns the merged analysis, or an early clarification or out-of-scope outcome, in `SupportHandoff`. The Orchestrator keeps only deterministic work.

## Boundaries & Constraints

**Always:**
- **Literal (rules route, no LLM call)** is either:
  - (a) exactly one `INTENT_PATTERNS` match, AND no cue word, matched as whole words case-insensitive (`after`, `since`, `again`, `keeps?`, `recur\w*`, `why`, `patch\w*`, `upgrad\w*`, `releas\w*`, `maintenance`, `changed`, `caused`; plain "change" is not a cue), AND no time phrase the regex leaves unparsed (`this morning|this afternoon|last night|tonight`, weekday names, `<n>am/pm`, `\d{1,2}:\d{2}`, `<n> (minutes|hours|days|weeks) ago`, while `filters.updated_after` is still None); or
  - (b) ticket refs present, and after removing the ref text (the whole match spans of the ivanti ref regexes, including words like "incident", "ticket", "#" and "no."; add `extract_refs(..., with_spans=True)` or reuse the module's regexes) and lookup words (`summarise/summarize/summary/show/open/get/details/detail/what/is/are/status/of/the/for/about/on/compare/and/vs/versus/tell/me/please`) no word of 3+ letters remains.

  Everything else takes the LLM route.

  Reason precedence: refs-lookup → cue (the first cue in text order; "since" is always reported as `cue:since`) → time → no-pattern / multi-pattern → single-pattern. A single-pattern reason names the matched pattern's intent, not `analysis.intent`.

  Over-routing harmless literal questions to the LLM (e.g. "how do I patch the jenkins agents", "open P1 incidents on SSO") is accepted.
- **Routing for the 13 cases in `eval/intent_set.yaml`:** rules for kafka-restart, outlook-slow, migration-status and compare-incidents; LLM for the other nine.
- **Unchanged from the previous spec:** the classifier, schema, dedicated client, `merge_classification` precedence, the out-of-scope rule (`in_scope=false` AND no refs AND regex intent `general`), the clarification rules, and the kill switch.
- **Byte-identical rules path:** on the rules route (or with the kill switch off), the Support Agent's `<query_analysis>` block and request are byte-identical to today.
- **Regex clarification stays in the Orchestrator:** a question the regex says needs clarifying ("help") is answered there; the Support Agent is never invoked.
- **Support Agent unavailable:** if its Opus loop raises LLMError, the Orchestrator's direct search uses the regex analysis only.
- Tests stay offline. Existing tests pass.

**Never:**
- Don't add a skill to the `SUPPORT_AGENT` persona or change its system prompt.
- No new `Intent` values.
- No search or index changes.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|---|---|---|---|
| Literal, single pattern | "how do I restart the kafka consumer without losing offsets" | rules route; no intent request; trace `route_intent` `route=rules reason=single-pattern:how_to` | N/A |
| Literal, refs lookup | "compare INC-10234 and INC-10240" | rules route, reason `refs-lookup` | N/A |
| Cue word | "users can't reach SAP after last night's patching" | LLM route, reason names the cue (`cue:after`) | N/A |
| Unparsed time | "payroll SSO failing since 9am" | LLM route (`cue:since`) | N/A |
| Refs + extra intent | "INC-10234 keeps coming back…" | LLM route | N/A |
| 0 or 2+ matches | "printer on floor 3" / "is there a runbook for when the VPN gateway is down?" | LLM route (`no-pattern` / `multi-pattern`) | N/A |
| Vague (LLM) | model says clarify, no refs | handoff outcome needs_clarification; no Opus request; Orchestrator replies with the guarded question | blocked or empty question → `DEFAULT_CLARIFICATION` |
| Out of scope | cafeteria; classifier in_scope=false, regex general, no refs | handoff outcome out_of_scope; no Opus request; Orchestrator replies `OUT_OF_SCOPE_MSG` | N/A |
| Classifier fails | LLM route, classify returns None | regex analysis; trace `classify_intent fallback=rules error=True`; loop runs | N/A |
| Opus down after understand | Support Agent loop raises LLMError | direct search with regex analysis; existing warning | N/A |

</frozen-after-approval>

## Code Map

- `src/itops_agent/retrieval/query_analyzer.py` -- add `IntentRoute` (`route: Literal["rules","llm"]`, `reason: str`) and `route_intent(analysis) -> IntentRoute`, implementing the literal rules from `analysis.normalized`. Reasons: `single-pattern:<intent>`, `refs-lookup`, `cue:<word>`, `time:<phrase>`, `no-pattern`, `multi-pattern`. Reuse `INTENT_PATTERNS` and `extract_refs`; keep `analyze_query` unchanged.
- `src/itops_agent/agents/support_agent.py`:
  - `SupportAgent.__init__(settings, llm, intent_llm: LLM | None = None)` sets `self.intent_classifier = IntentClassifier(settings, intent_llm or llm)`. Update the IntentClassifier docstring ("Orchestrator falls back" → "Support Agent falls back").
  - New `understand(question, analysis, usage, trace) -> QueryAnalysis`:
    - If the kill switch is off, return the analysis unchanged with no step.
    - Otherwise record `route_intent` as `AgentStep(agent="Support Agent", skill="query-understanding", action="route_intent", detail="route=<r> reason=<why>")`.
    - On the llm route, classify, merge, and record `classify_intent` (same detail and error format as today, agent "Support Agent", same skill).
  - `run(...)` calls `understand` first. If the merged analysis is out of scope (the rule above) or needs clarification, it returns `SupportHandoff(stopped_reason="out_of_scope" | "needs_clarification", analysis=merged)` before `_seed` and before any Opus call. Otherwise it continues with the merged analysis.
  - `SupportHandoff` gains `analysis: QueryAnalysis | None = None`, always set on return.
- `src/itops_agent/orchestrator.py`:
  - Remove the classify, merge and out-of-scope code and the `intent_classifier` attribute. Keep the regex `analyze_query`, the regex-clarification early return, and `OUT_OF_SCOPE_MSG`.
  - Build `SupportAgent(settings, llm, intent_llm)`, and update the module docstring.
  - Handle the early outcomes inside the existing try, right after the refusal check and before the `dropped_findings`/`injection_flags` warnings. The early handoff has `iterations=0` and still logs `support_agent_done`. Trace order: delegate → route_intent → classify_intent → out_of_scope → respond.
  - Understand/classify time counts toward `support_agent` (there is no `classify` timing key). The classifier still records usage on the shared UsageMeter, including when Opus fails afterwards.
  - After `run`:
    - `stopped_reason == "out_of_scope"` → `step("out_of_scope", ...)`, then respond insufficient_evidence with `OUT_OF_SCOPE_MSG`, confidence none.
    - `stopped_reason == "needs_clarification"` → guard the question with `guard.check(q, "OUTPUT")` (falling back to `DEFAULT_CLARIFICATION`), then respond.
    - Otherwise `analysis = handoff.analysis or analysis` for `select_evidence`.
- `tests/test_intent_classifier.py`:
  - Repoint the wiring test to `orch.support_agent.intent_classifier`.
  - These questions become literal; rephrase them to stay on the LLM route and add `assert llm.intent_requests`. Expectations stay unchanged.
    - "checkout is throwing 502 errors" → "checkout keeps throwing 502 errors" in `test_non_llm_errors_and_odd_shapes_fall_back`, `test_secondary_intents_reach_evidence_selection`, `test_classifier_down_falls_back_to_rules`, and the first half of `test_out_of_scope_is_only_a_hint_when_regex_disagrees_or_refs_present`.
    - "what about INC-10234" / "#10234" → "INC-10234 is back again" in the second half of that test and in `test_refs_present_model_asks_to_clarify_is_ignored`.
  - Add `tests/test_intent_route.py`: `route_intent` for every matrix row, all 13 eval cases, the reason strings and precedence, plus "summarise incident 10234", "#3301" and "ticket #3301" (`refs-lookup`) and "INC-10234 is failing" (`single-pattern:troubleshoot`).
- `eval/intent_set.yaml` -- add `route: rules|llm` to each case. `eval/run_intent_eval.py` -- apply `route_intent` first, classify only on the llm route, check `route`, and report the number of LLM calls skipped.
- Architecture spine + `.memlog.md`:
  - AD-21: the deterministic gate first, owned by the Support Agent's understand step, with early outcomes in the handoff.
  - AD-5: control flow `analyze (regex) → regex-clarify? → Support Agent (understand → early outcome | tool loop) → …`.
  - Note that the classifier is not a Support Agent tool (AD-10), and fix AD-6's wording, which says the Orchestrator owns the classifier client.

## Tasks & Acceptance

**Execution:**
- [x] `src/itops_agent/retrieval/query_analyzer.py` -- `IntentRoute` and `route_intent`.
- [x] `src/itops_agent/agents/support_agent.py` -- ownership, `understand`, early outcomes, `SupportHandoff.analysis`.
- [x] `src/itops_agent/orchestrator.py` -- remove the classifier, handle handoff outcomes, use `handoff.analysis`.
- [x] `tests/test_intent_route.py` (new), `tests/test_intent_classifier.py` -- the matrix, the 13 routes, and the moved wiring.
- [x] `eval/intent_set.yaml`, `eval/run_intent_eval.py` -- the route column and skipped-call count.
- [x] Architecture spine + memlog -- AD-21 and AD-5 amendments.

**Acceptance Criteria:**
- Given a literal question, when asked, then `llm.intent_requests` is empty and the Support Agent request equals the kill-switch-off request.
- Given the existing suite, when run, then it passes; any changed test only moves an attribute path or rephrases a question to stay on its intended route.

## Implementation Notes

- "since" is always reported as `cue:since` when present, even if another cue comes first in the text ("why is SSO failing since 9am" → `cue:since`); otherwise the first cue in text order, as the lowercased matched word (`cue:keeps`, `cue:patching`).
- Ref spans come from a new `ivanti.ref_spans(text)` (whole match spans of `_SHORT_RE`, `_WORD_RE`, `_BARE_RE`) rather than a `with_spans` flag, so `extract_refs` keeps its return type.
- Weekday names include the plural (`mondays`); `<n>am/pm` allows a space (`3 pm`).
- Early outcomes are detected inside the `support_agent` timer but answered after it exits, so `latency_ms` includes `support_agent`; the needs_clarification outcome records a `needs_clarification` step (`source=llm guarded=<bool>`).

## Spec Change Log

## Review Triage Log

| # | Source | Finding | Verdict | Evidence | Route |
|---|---|---|---|---|---|
| 1 | blind | The Opus-down fallback discards the classifier result, yet AD-21's "Prevents" still claims fallback-search benefit | low | Regex-only fallback is the spec's frozen rule, so the code is correct; the AD-21 text is stale. Fix the doc. | patch |
| 2 | blind | Literal-looking off-topic questions ("how do I bake sourdough bread") skip out-of-scope detection | low | Real, but an inherent consequence of the user's deterministic-first decision. Document it in AD-21 as an accepted trade-off; no code change. | patch |
| 3 | blind/edge | `classify` timing key removed | false | The spec explicitly says there is no `classify` key; the time counts toward `support_agent`. | reject |
| 4 | blind | Early-outcome answers omit `support_agent` from latency_ms | low | Confirmed: `respond()` runs inside `with timed(...)`, so the key is missing (implementer saw `{'analyze': 0}`). Return after the with-block. | patch |
| 5 | blind | The needs_clarification early outcome has no trace step | low | out_of_scope has one and clarification has none; adding one step is trivial. | patch |
| 6 | blind | Cue list leaves out deploy*/roll*/changes | false | `deploy` is already in the change_correlation pattern, so those questions match it. "Anything deployed … this week" is literally change correlation; the regex parses the window. No mis-routing shown. | reject |
| 7 | blind/edge×2 | refs-lookup ignores tokens under 3 letters, so "INC-10234 at 3pm" is a lookup | low | Real, but a pure id lookup fetches the ticket by id, so a dropped time phrase has negligible effect; the fix adds branches. | reject |
| 8 | blind | Time regex matches `host:8080`; only `updated_after` is checked | false | `\d{1,2}:\d{2}\b` needs digits before the colon and a boundary after, so `host:8080` and `1:8080` don't match. SearchFilters does have `updated_before`, but `analyze_query`/`_time_window` never set it (the regex only produces `updated_after`), so checking `updated_after` is equivalent. | reject |
| 9 | blind/edge | Eval reads `case["route"]` (KeyError); test hard-codes 13 cases | low | Developers adding cases will hit it. `.get` and dropping the count assert are direct fixes. | patch |
| 10 | blind | Classifier eval coverage reduced; no force-classifier flag | low | A design consequence; a flag is scope growth. | reject |
| 11 | blind | `intent_llm or llm` default could escalate refusals | false | The default is defined by both specs; production wiring via container is tested. | reject |
| 12 | blind | Module table lacks route_intent/IntentRoute/ref_spans; orchestrator restates the OOS condition | low | Table: a direct doc fix (patch). Restated condition: the fix adds a handoff field, low drift risk (reject). | patch (table only) |
| 13 | edge | Time phrases missed: weekend, overnight, midnight, noon, a.m./p.m. with dots | low | Real: "outage overnight" stays on the rules route with no window. Adding them to UNPARSED_TIME_RE is a direct fix. | patch |
| 14 | vgap | No verification gaps | — | Reviewer confirmed every changed behaviour has a covering test. | — |

## Verification

**Commands:**
- `uv run pytest -q` -- expected: all pass.
- `uv run ruff check src tests eval` -- expected: clean.
- `uv run python eval/run_intent_eval.py` -- expected: route checks pass for all 13 cases (other checks need live Bedrock).
