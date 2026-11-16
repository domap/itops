---
title: 'LLM intent classification before the Support Agent'
type: 'feature'
created: '2026-11-07'
status: 'done'
route: 'dispatch'
review_loop_iteration: 0
baseline_commit: 'NO_VCS'
context:
  - '{project-root}/_bmad-output/planning-artifacts/architecture/architecture-itops-2026-10-30/architecture.md'
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** Intent comes only from regex in `retrieval/query_analyzer.py`. It gives one intent per question, misses paraphrases and mixed intents ("after last night's patching", "keeps coming back", "timing out"), misses "since 9am", and does not ask for detail on vague questions ("printer on floor 3"). That wrong intent steers the Support Agent's hints, evidence diversity and fallback search.

**Approach:** Add one small-model call (`anthropic.claude-haiku-5-5`, structured JSON output) after the regex analyzer. Merge its result into `QueryAnalysis`: primary and secondary intents, service, symptom, a time-window bucket, scope, clarification and suggested skills. Regex keeps the exact signals (ticket ids, numbers, priorities, statuses, explicit time phrases) and is the fallback when the call fails.

## Boundaries & Constraints

**Always:**
- Ticket ids, record numbers, priorities, statuses and acronym expansions come only from regex. A regex-parsed time window beats the model's bucket.
- The classifier goes through `LLM.create` (AD-6). It uses `output_config.format` json_schema and effort `low`. No tools, no forced `tool_choice`, no sampling params. The system prompt is frozen in `agents/personas.py`.
- Any classifier failure (LLMError, refusal, max_tokens, invalid JSON or enum) falls back to regex-only analysis with `intent_source="rules"`. The request never fails because of the classifier.
- The result guides the Support Agent but never restricts which tools it may call.
- `ITOPS_INTENT_CLASSIFIER_ENABLED=false` restores today's behaviour exactly.
- Tests stay offline (AD-9).
- Decision (2026-11-07): out-of-scope short-circuits only when the classifier says `in_scope=false` AND there are no ticket refs AND the **regex** intent (`rules_intent`) is `general`. Otherwise it is a hint only.
- Intent precedence: when refs exist and the regex intent is `lookup`, the primary stays `lookup` and the model's intents become secondaries. If the model's primary is `general` and the regex intent is not, the regex intent stays primary. Otherwise the model's primary wins and a regex intent that differs (and is not `general`) is appended to the secondaries. Secondaries are deduped, exclude the primary and exclude `general`. `filters.doc_types = doc_types_for_intents([primary, *secondaries])`; an empty union means no restriction, as today.
- Clarification: `needs_clarification = (regex OR model) AND no refs`. The classifier is skipped when the regex already asks to clarify. `merge_classification` sets the model's question (stripped, ≤300 chars). The orchestrator runs `self.guard.check(q, "OUTPUT")` on it before responding; if the question is empty or blocked, use the existing regex default text.
- Refusals never escalate: the classifier uses its own `BedrockClaude` built in `container.py` with no refusal-fallback middleware, `timeout=intent_timeout_s` and `max_retries=1`.

**Never:**
- No new `Intent` enum values.
- No changes to search DSL, `retrieval/search.py` or the index contract.
- Don't send the model ticket bodies or evidence, only the redacted question.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|---|---|---|---|
| Mixed intent | "users can't reach SAP after last night's patching" | primary troubleshoot, secondary includes change_correlation; evidence diversity reserves INCIDENT, SOP, PROBLEM, CHANGE | N/A |
| Recurring ticket | "INC-10234 keeps coming back, what's the permanent fix" | record_ids ["INC-10234"] (regex); intents include lookup + root_cause | N/A |
| Time phrase regex misses | "SSO login failing since 9am" | bucket `today` → updated_after = now − 1 day | N/A |
| Vague | "printer on floor 3" | status needs_clarification with the model's question; Support Agent not called | N/A |
| Refs present, model asks to clarify | "#3301" | no clarification (refs win) | N/A |
| Out of scope, regex agrees | "What is the cafeteria menu for Friday?" (classifier in_scope=false, no refs, regex intent general) | status insufficient_evidence, `OUT_OF_SCOPE_MSG`, confidence none, no sources; Support Agent not called | N/A |
| Out of scope, regex disagrees | classifier in_scope=false but refs present or regex intent ≠ general | search runs normally; `in_scope=false` passed as a hint | N/A |
| Classifier down | LLMError / refusal / bad JSON | regex analysis used; trace step `classify_intent` detail `fallback=rules` | logged warning, no user warning |
| Disabled | flag false | no classifier request made | N/A |

</frozen-after-approval>

## Code Map

- `src/itops_agent/models.py` -- add `IntentClassification`. Every field is required, with `additionalProperties: false`:
  - `primary_intent`: Intent
  - `secondary_intents`: Intent[]
  - `service`, `symptom`, `clarification_question`: string | null
  - `time_window`: enum `none|last_hour|today|last_24h|last_7d|last_30d|last_90d|last_year`
  - `in_scope`, `needs_clarification`: bool
  - `suggested_skills`: list[str] in the model, sent as an enum of the 5 Support Agent skill names minus `handoff`; unknown skills are dropped after validation

  The model uses `ConfigDict(extra="forbid")`. The classifier hand-builds the request schema: Intent values, the skill names, and `anyOf [string, null]` for nullable fields.

  Extend `QueryAnalysis` with `secondary_intents`, `rules_intent: Intent | None = None` (set by `merge_classification` to the incoming regex intent before overriding), `intent_source` (`rules`|`llm`), `service`, `symptom`, `suggested_skills` and `in_scope`; the defaults keep current behaviour.
- `src/itops_agent/retrieval/query_analyzer.py` -- keep `analyze_query` behaviour unchanged, but move its clarification text into a constant `DEFAULT_CLARIFICATION` that the orchestrator also uses. Add `merge_classification(analysis, cls, now: datetime | None = None)` (it defaults to UTC now; the bucket sets `updated_after` only when the regex left it None; the question is truncated, not rejected) and `doc_types_for_intents(intents)` (a union; any intent mapped to `[]` means no type restriction).
- `src/itops_agent/agents/intent_classifier.py` (new) -- `IntentClassifier(settings, llm).classify(question, usage) -> IntentClassification | None`. The schema is built from the enums; the user message carries the question only.
  1. Call `usage.add(response.usage)` first, so failed calls still count.
  2. If `stop_reason` is `refusal` or `max_tokens`, return None.
  3. Otherwise take the first `text` block and run `model_validate_json` on it.
  4. On `LLMError`, `ValidationError` or `ValueError`, log a warning and return None. No partial merges.
- `src/itops_agent/agents/llm.py`, `src/itops_agent/container.py` -- `BedrockClaude(settings, *, fallback_models: list[str] | None = None, timeout: float | None = None, max_retries: int = 3)`. `None` means use settings; `[]` means no middleware. `container.build_intent_llm(settings)` (also used by the eval script) builds the classifier client with no fallback, `timeout=intent_timeout_s` and `max_retries=1`, and passes it to `Orchestrator(..., intent_llm=...)`. When `intent_llm` is not given, it defaults to the main `llm`.
- `src/itops_agent/agents/personas.py` -- add `INTENT_CLASSIFIER_SYSTEM` (frozen, with brief intent definitions plus 3–4 mixed-intent examples).
- `src/itops_agent/orchestrator.py:125-131` -- classify after `analyze_query` (unless disabled or regex already asks to clarify), merge, then run the out-of-scope check, then the clarification check.
  - Trace: `AgentStep(agent="Orchestrator", action="classify_intent", detail="source=llm primary=<i> secondary=[...]")`, or `detail="fallback=rules", error=True`. No step when disabled.
  - Pass `[analysis.intent, *analysis.secondary_intents]` to `select_evidence`.
  - Add the constant `OUT_OF_SCOPE_MSG = "That looks outside IT operations, so I didn't search Ivanti, Confluence or SharePoint. If it is an IT issue, add the affected service, the error message or a ticket number."`
- `src/itops_agent/retrieval/context.py:26-53` -- `select_evidence` accepts `Intent | Sequence[Intent]`, normalised with `[intent] if isinstance(intent, Intent) else list(intent)` (Intent is a StrEnum, so a plain Sequence check would iterate its characters); the diversity reserve walks every intent's types in order, deduped, still capped by `top_k`.
- `src/itops_agent/agents/support_agent.py:98-110` -- `_analysis_block` adds `secondary_intents`, `service`, `symptom`, `suggested_skills`, `in_scope` and `intent_source`, emitted only when `intent_source == "llm"`, omitting None and empty lists or strings but always emitting booleans (`in_scope`), and keeping `sort_keys`. For rules-only analysis the block is byte-identical to today.
- `src/itops_agent/config.py` -- `intent_classifier_enabled=True`, `intent_model="anthropic.claude-haiku-5-5"`, `intent_effort="low"`, `intent_max_tokens=2048`, `intent_timeout_s=15.0`.
- `tests/fakes.py:152-171` -- `ScriptedLLM.__init__` gains `intent: list[Any] | None = None` and routes requests with `"format" in params.get("output_config", {})` to it (`tests/test_intent_classifier.py` has its own build helper), kept in a separate `intent_requests` list so existing `requests` indices don't shift. An empty `intent` script raises `LLMError`, so existing tests take the fallback path unchanged.
- `eval/intent_set.yaml` + `eval/run_intent_eval.py` (new) -- the cases in Design Notes. Each case has `primary_in`, `expect_intents` (all must appear in primary ∪ secondaries), `clarify`, `in_scope`, and an optional `time_window` bucket. It runs the classifier plus merge against real Bedrock and prints accuracy. Kept out of `golden_set.yaml`, whose cases need index-specific sources.
- Architecture spine + `.memlog.md` -- new AD-21: the classifier is a pipeline step, not a Persona; its prompt is a frozen constant; no tools; `output_config.format` is allowed for classification only, never for the Answer (AD-1). AD-5 control flow gains the classify step. Add `ITOPS_INTENT_MODEL` and `ITOPS_INTENT_EFFORT` to the Config convention row.

## Tasks & Acceptance

**Execution:**
- [x] `src/itops_agent/config.py`, `src/itops_agent/models.py` -- settings and models above.
- [x] `src/itops_agent/agents/personas.py`, `src/itops_agent/agents/intent_classifier.py` -- prompt and classifier with fallback-safe parsing.
- [x] `src/itops_agent/retrieval/query_analyzer.py` -- merge and union helpers per the Always rules.
- [x] `src/itops_agent/retrieval/context.py`, `src/itops_agent/agents/support_agent.py`, `src/itops_agent/orchestrator.py` -- wiring, including the out-of-scope rule.
- [x] `tests/fakes.py`, `tests/test_intent_classifier.py` (new) -- cover every I/O matrix row, the merge precedence, multi-intent diversity, and the request shape (model, `output_config.format`, no `tools`/`tool_choice`/`temperature`).
- [x] `eval/intent_set.yaml`, `eval/run_intent_eval.py` -- classifier eval and accuracy summary.
- [x] Architecture spine + memlog -- AD-21 and the AD-5 amendment.

**Acceptance Criteria:**
- Given the existing test suite, when it runs, then every test passes unchanged.
- Given a classifier success, when the answer is returned, then `trace` contains a `classify_intent` step naming the intents and source `llm`, and `usage.calls` counts the extra call.

## Implementation Notes

- Classifier user message wraps the redacted question in `<question>` tags (prompt says to treat it as data); nothing else is sent.
- `merge_classification` returns a new `QueryAnalysis` (model_copy) rather than mutating its input.
- OUTPUT guardrail runs on the clarification only when it came from the model (`intent_source == "llm"`), so regex-only/disabled behaviour makes no extra guard call.
- `tests/test_orchestrator.py`: one pre-existing ruff RUF015 (`[...][0]` → `next(...)`) fixed so `ruff check src tests eval` is clean; behaviour identical.
- Live eval not verified: the local Bedrock bearer token had expired (403); the script ran end to end on the fallback path.

## Spec Change Log

## Review Triage Log

| # | Source | Finding | Verdict | Evidence | Route |
|---|---|---|---|---|---|
| 1 | blind | Merge narrows `doc_types` for fallback search (regex troubleshoot, model how_to → SOP only) | false | The precedence rule appends regex `troubleshoot` as a secondary, so the union holds an unrestricted intent and gives `[]`. When regex is `general`, narrowing is the intended spec behaviour, and AD-7 relaxes filters if nothing matches (search.py:236). | reject |
| 2 | blind/edge | Model time bucket hard-filters when the question has no period | low | Real only if the model invents a bucket; the prompt says "no period → none". It affects only the fallback search and hints, the bucket is spec-mandated, and AD-7 relaxation applies. The fix adds branches. | reject |
| 3 | blind | Model alone can force clarification on a question regex accepted | maybe-false | `(regex OR model)` is the spec rule. Whether Haiku over-asks needs the live eval (case outlook-slow expects clarify=false). Would be medium. | defer |
| 4 | blind | `</question>` in user text breaks out of the wrapper | low | Real: the text is not escaped. Impact is limited to the user's own request, but the fix is a one-line neutralisation. | patch |
| 5 | blind/edge×4 | classify catches only LLMError/ValidationError/ValueError; other errors (unmapped SDK or credential errors, AttributeError on odd shapes) fail `ask()` | medium | llm.py maps only anthropic API errors. Non-anthropic or attribute errors propagate through the orchestrator call site, which has no try. This breaks the spec's "never fails the request". | patch |
| 6 | blind | Comment claims the prompt is frozen "for caching" but no cache_control is sent | low | The personas.py comment is misleading to developers. Fix by correcting the comment. | patch |
| 7 | blind | max_tokens comment says thinking is on but the request sends no `thinking` | false | Haiku 5.5 runs adaptive thinking by default when `thinking` is omitted (claude-api skill table). | reject |
| 8 | blind | Extra latency is not measured | false | `timed(timings, "classify")` records it in `latency_ms`; alarms are AD-20 infrastructure, out of this diff. | reject |
| 9 | blind | `today` bucket = 1 day, `last_30d` = 31 days | false | Exactly as the spec's Design Notes define, to avoid timezone math. | reject |
| 10 | blind | Support Agent persona doesn't explain the new hints (`in_scope=false` might make it decline) | maybe-false | Needs a live run to see whether the agent declines. Would be medium; the fix changes the persona prompt. | defer |
| 11 | blind | New `ITOPS_INTENT_*` settings missing from operator docs | low | `.env.example` lists the other model and effort settings but not these. Operators will meet this. The fix is a direct addition. | patch |
| 12 | blind | Out-of-scope reply uses the INSUFFICIENT_EVIDENCE status | false | The status is the spec's frozen decision. | reject |
| 13 | blind | Out-of-scope short-circuit leaves no trace step explaining why | low | The trace shows only `respond`. A one-line step fixes it. | patch |
| 14 | blind/edge | Eval script has no exit code or threshold; empty YAML crashes it | low | A manual tool, unlikely to meet empty input; the fix adds branches. | reject |
| 15 | blind | Refs + regex lookup always force LOOKUP primary | false | That is the spec's frozen precedence rule. | reject |
| 16 | blind | Several combined paths untested (OOS+clarify, PII redaction, fallback direct search with model filters) | low | Covered in part by rows 17–20. The rest are low-likelihood combinations; adding them is scope growth. | reject |
| 17 | vgap | `build_orchestrator` wiring of `build_intent_llm` untested | medium | Pre-verified: removing `intent_llm=` passes every test. | patch |
| 18 | vgap | Default `BedrockClaude(settings)` after the refactor is untested (could lose refusal middleware) | medium | Pre-verified gap. | patch |
| 19 | vgap | Orchestrator never tested passing secondary intents to `select_evidence` | medium | Pre-verified: reverting orchestrator.py:177 passes every test. | patch |
| 20 | vgap | `suggested_skills` hint never asserted | low | Pre-verified gap; a one-line assertion. | patch |
| 21 | vgap | Every classifier fallback shows `error=True` in the UI trace | false | `error=True` on fallback is the spec's trace format. | reject |
| 22 | edge | Clarification truncated mid-word at 300 chars | low | Cosmetic; >300-char questions are unlikely; the fix adds logic. | reject |
| 23 | edge | A plain `str` intent passed to `select_evidence` iterates characters | false | No caller passes a plain str; the signature is typed Intent. | reject |
| 24 | edge | Existing test line edited, contradicting "tests pass unchanged" | false | `[...][0]` → `next(...)` is semantically identical (a ruff fix); the fakes change is spec-mandated. | reject |

## Design Notes

Time-window buckets avoid clock and timezone math in the model: `none | last_hour | today | last_24h | last_7d | last_30d | last_90d | last_year` map to fixed deltas: `last_hour` 1 h, `today` and `last_24h` 1 day, `last_7d` 7 days, `last_30d` 31 days (matching the regex month), `last_90d` 90 days, `last_year` 365 days, and `none` no filter. "Since 9am" maps to `today`. `suggested_skills` is filtered to the Support Agent's skill names before it reaches the prompt. The Haiku call runs with adaptive thinking on by default at effort `low`, so `max_tokens` leaves room for thinking. LOOKUP, TROUBLESHOOT and GENERAL map to no type restriction, so most mixed intents end up unrestricted. That is intended: hints never narrow the search.

Eval cases (primary_in · expect_intents · flags):
1. "payroll portal SSO login failing since 9am, seen this before?" · troubleshoot · troubleshoot · window today
2. "users can't reach SAP after last night's patching" · troubleshoot, change_correlation · both
3. "is there a runbook for when the VPN gateway is down?" · how_to · how_to, troubleshoot
4. "why does the billing batch keep timing out every month end" · root_cause, troubleshoot · both
5. "INC-10234 keeps coming back, what's the permanent fix" · lookup · lookup, root_cause
6. "anything deployed on the payments API this week? latency is up" · change_correlation, troubleshoot · both
7. "who owns the order service and what's its escalation path" · lookup, general · — · in_scope
8. "how do I restart the kafka consumer without losing offsets" · how_to · how_to
9. "printer on floor 3" · any · — · clarify
10. "compare INC-10234 and INC-10240" · lookup · lookup
11. "Outlook is slow for the finance team" · troubleshoot · troubleshoot
12. "status of the database migration change" · status · status
13. "What is the cafeteria menu for Friday?" · any · — · in_scope false

## Verification

**Commands:**
- `uv run pytest -q` -- expected: all pass, including the new tests.
- `uv run ruff check src tests eval` -- expected: clean.
- `uv run python eval/run_intent_eval.py` -- expected (needs Bedrock access): prints per-case results and a primary-intent accuracy summary.
