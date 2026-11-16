---
title: 'Agent-driven clarification after searching'
type: 'feature'
created: '2026-11-09'
status: 'done'
route: 'dispatch'
review_loop_iteration: 1
baseline_commit: 'NO_VCS'
context:
  - '{project-root}/docs/project-context.md'
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** Clarification happens only before search (the regex says the question is too short, or the intent classifier says it is vague) or, since 2026-11-09, when the answer cites nothing (a generic `NO_MATCH_CLARIFICATION`). A question that names something but is still ambiguous gets a best-guess answer instead of a question back. Examples: two unrelated incidents match "the payment issue last week", "password reset" could mean SAP, SSO or a domain account, or a key detail such as which store, environment or period changes the answer. The engineer wants the agent to ask whenever it needs clarification, then continue once they reply.

**Approach:** The Support Agent decides, after searching, whether it can answer without guessing. If it can't, it returns a tailored clarifying question in its handoff, naming the candidates it found. The Orchestrator then skips the Summary Agent and returns `needs_clarification` with that question and the candidate records. The pre-search checks stay as they are. The generic no-match rule stays as a backstop.

**Decisions (2026-11-09):**
- *Only when blocking:* the agent asks only when it would otherwise have to guess, or when the answer differs materially between interpretations. Otherwise it answers and lists the gaps.
- *Clickable options:* the agent may offer up to 4 short choices (`clarification_options: list[str]`, [] = none) on `AgentAnswer`. The UI shows each as a button that re-asks "original question + chosen option". The "Add details to my question" button stays for free text.
- *One clarification round, then "not found"* (2026-11-09, after review): a reply to a clarification is sent with a request flag (`clarification_reply: true`). On a reply the assistant never asks again. If the Support Agent would still ask, or nothing matches, it returns `insufficient_evidence` (confidence `none`): "no matching records in Ivanti, Confluence or SharePoint" with suggestions, and the records it found as sources. A reply skips the pre-search clarification checks and goes straight to searching.

## Boundaries & Constraints

**Always:** the clarification question passes the OUTPUT guard (fallback `DEFAULT_CLARIFICATION`), as in AD-21. A question that names a record id the tools never returned is replaced, using the same unknown-id rule as handoff findings. Status `needs_clarification`, confidence `none`, `sources` = the selected evidence (may be empty). Trace step `needs_clarification` with `source=support_agent`. Each clarification ends the request: the engineer's reply is a new ask (original question + detail) carrying `clarification_reply: true`.

**Never:** no server-side conversation state or multi-turn memory. No new API fields other than `clarification_options` (response) and `clarification_reply` (request, optional, default false). No Summary Agent call when the agent asks for clarification. No change to the regex gate, `route_intent` or the intent classifier, except that a reply ignores their "needs clarification" outcome. No change to retrieval queries or the index.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Ambiguous match | Searches return 2+ distinct candidates, and the answer depends on which one is meant | `needs_clarification`, the question names the candidates, `sources` = candidates, Summary Agent not called | N/A |
| Missing key detail | Results differ by store, environment or period, and the question doesn't say which | `needs_clarification` asking for that detail | N/A |
| Nothing matches | Agent finds no relevant records | `needs_clarification` with the agent's tailored question (not the generic text) | Agent gives no question → existing `NO_MATCH_CLARIFICATION` backstop |
| Clear question | One clear match, or a ticket id that resolves | Unchanged: `answered` | N/A |
| Unsafe or invented question | Question fails the OUTPUT guard, or names an unretrieved record id | `DEFAULT_CLARIFICATION` is used | trace `guarded=true` |
| Agent never hands off | Max iterations reached, or refusal | Unchanged behaviour | N/A |
| Reply, still no match or still ambiguous | `clarification_reply: true`, the agent asks again or cites nothing | `insufficient_evidence`, confidence `none`, "not found" message with suggestions, sources kept; never `needs_clarification` | N/A |
| Reply, vague by the pre-search checks | `clarification_reply: true`, regex or classifier says vague | Search proceeds (no early clarification) | N/A |
| Reply, answerable | `clarification_reply: true`, clear match | `answered` as usual | N/A |

</frozen-after-approval>

## Code Map

- `src/itops_agent/agents/support_agent.py` -- `HANDOFF_DEFINITION` (strict schema: every property must be in `required`), `SupportHandoff`, `_accept_handoff` (unknown-id check via `extract_refs` + `known_record_ids/numbers`), `run` (early `needs_clarification` from `understand`; user content blocks; handoff trace detail).
- `src/itops_agent/agents/personas.py` -- `SUPPORT_AGENT.instructions`. `test_system_prompts_render_persona_and_skills_and_are_stable` checks the prompt stays static: keep per-request text out of it.
- `src/itops_agent/orchestrator.py` -- `ask()`: step 2 regex clarification, step 3 Support Agent early outcomes, `select_evidence` (`pinned_ids`), step 7 no-match backstop (`NO_MATCH_CLARIFICATION`, "Closest records (not a match)", `_sources_markdown`).
- `src/itops_agent/api/app.py` -- `AskRequest` (L35), `ask` route (L62) calls `orchestrator.ask`. `src/itops_agent/cli.py` L24 also calls it (keep the default).
- `src/itops_agent/models.py` -- `AgentAnswer.clarification_question` (L201).
- `ui/src/api.ts` `ask()` (L86); `ui/src/App.tsx` `submit` (L77, `Composer`'s button passes its click event to `onSubmit`); `AnswerCard` `onFollowUp` (L186, pre-fills the composer); `ui/src/components/AnswerCard.tsx` `.clarify` block; `ui/src/types.ts`. Vitest runs in node with no DOM library, so test pure functions and hook-free components.
- `tests/test_orchestrator.py` -- `build()`, `message`, `tool_use`, `SUPPORT_TOOL_TURN`, `SUPPORT_HANDOFF`, `NO_MATCH_HANDOFF`, `cited_answer`. Handoff fixtures need the new schema fields.
- `eval/golden_set.yaml`; docs: `docs/low-level-design.md` (§3 diagram, §4.2, §4.5, §5, §4.14 UI, example response), `docs/project-context.md`, PRD FR-8 / UJ-5, architecture AD-5 / AD-21, planning `.memlog.md` files.

## Tasks & Acceptance

**Execution:**
- [x] `src/itops_agent/agents/support_agent.py` -- handoff schema and `SupportHandoff` gain `clarification_question` ('' = none) and `clarification_options` ([] = none). `_accept_handoff`: a question naming an unknown id, or longer than 400 characters, → `DEFAULT_CLARIFICATION` with no options. Options: strip, drop empty, duplicate, unknown-id or over-80-character ones (exactly 80 is kept), keep at most 4. Handoff trace detail adds `clarify=yes|no`. `run(..., clarification_reply=False)`: on a reply, ignore the `understand` step's `needs_clarification`, and add a user-content note that this is the engineer's reply to a clarifying question, so the agent should not ask again.
- [x] `src/itops_agent/agents/personas.py` -- instructions: ask only when blocking (Decisions). One short question (at most 400 characters) naming the candidates or the missing detail. Options are concrete answers the engineer can send as-is (record ids with a short title, named services, environments, periods), at most 80 characters, at most 4. Never placeholders such as "a ticket number" or "the error message"; use [] when the answer needs free text. Only name records the tools returned. When the input says it is a reply, do not ask again.
- [x] `src/itops_agent/models.py` -- `AgentAnswer.clarification_options: list[str]`.
- [x] `src/itops_agent/api/app.py`, `src/itops_agent/orchestrator.py` -- `AskRequest.clarification_reply: bool = False` passed to `ask(..., clarification_reply=False)`. Not a reply: the regex clarification is unchanged. The agent-question exit comes right after `select_evidence`, re-selected with `pinned_ids` plus the ids named in the question and options, and before the empty-evidence exit. The question and options go through the OUTPUT guard together; on failure use `DEFAULT_CLARIFICATION` with no options. Body = question + "### Closest records" list when there is evidence. Trace `needs_clarification source=support_agent guarded=<bool> options=<n>`. The step-7 backstop uses `NO_MATCH_CLARIFICATION` directly. On a reply: skip the regex clarification; an agent question or a no-match backstop → `insufficient_evidence` with a `NOT_FOUND_AFTER_REPLY` message (no matching records + suggestions), the sources, and trace `not_found_after_reply`.
- [x] `ui/src/types.ts`, `ui/src/api.ts`, `ui/src/App.tsx`, `ui/src/components/AnswerCard.tsx` (+ styles) -- `ask(question, signal, opts?)` sends `clarification_reply`. Option buttons go in a `role="group"` with an `aria-label`; a click asks "original question\n\n<option>" straight away as a reply. "Add details to my question" pre-fills the composer and marks the next submit as a reply (cleared by "New question", or when the composer is emptied). Put the decision about what to ask in a pure exported helper (e.g. `resolveAsk`) so it can be unit-tested.
- [x] Tests: `tests/test_orchestrator.py` (every matrix row, option clean-up including the 80/81-character boundary, the long-question cap, pinned candidates kept in sources), `tests/test_personas.py` (required fields; assert `type`/`items` directly), API test (`clarification_reply` accepted and passed through), UI tests (`Clarify` rendering and clicks, `resolveAsk`, the `api.ts` request body).
- [x] `eval/golden_set.yaml` -- 2 ambiguous cases with `expected_status: needs_clarification`.
- [x] Docs from the Code Map -- the clarification flow, the reply flag, the "not found after a reply" rule, and the UI behaviour (option click sends straight away).

**Acceptance Criteria:**
- Given an ambiguous question, when the Support Agent hands off with a question, then 0 Summary Agent requests are made and the UI shows the question, the option buttons and the candidate records.
- Given a clarification, when the engineer picks an option or adds details and submits, then the new ask carries `clarification_reply: true` and returns `answered` or `insufficient_evidence`, never `needs_clarification`.
- Given the full suite, when `uv run pytest`, `uv run ruff check src tests`, `cd ui && npm test && npm run typecheck` run, then all pass.

## Implementation Notes

## Spec Change Log

- 2026-11-09, review loop 1. Trigger: a live check showed an endless clarification loop on replies (CMDB → option → asked again), and that options were placeholders. Amended: Decisions (one round, then "not found"; human-approved), the matrix (3 reply rows), Boundaries (`clarification_reply`), and Tasks (reply flag end to end; concrete options only; 400-character question cap; candidates pinned in evidence; backstop uses `NO_MATCH_CLARIFICATION` directly; 80-character boundary; `resolveAsk` helper; aria group; docs). Known-bad states avoided: re-asking forever, placeholder options sent as answers, a dead backstop branch, candidates missing from sources, an unbounded question bypassing grounding. KEEP from attempt 1 (diff in the session scratchpad, `diff-attempt1.patch`): the strict schema with both fields required; `_accept_handoff` sanitising (strip, dedupe, unknown-id drop, trim to 4; replaced question loses its options); the orchestrator exit before the Summary Agent with the guard over question + options; the hook-free `Clarify` component with `followUpText`, tested by calling it as a function in node vitest; the test helpers `asking_handoff`, `summary_requests`, `clarify_step`, `BlockingGuard`; the docs coverage list (LLD, project-context, PRD FR-8/UJ-5/FR-41, AD-5/AD-21, memlogs).

## Review Triage Log

Review pass 1 (2026-11-09): blind, edge-case and verification-gap layers, plus a live check.

- Clarification loop: replying to a clarification can be asked again indefinitely (blind, edge) — **high**, confirmed live. "…CMDB\n\nCMDB sync or import failures" and "…\n\nCMDB discovery issues" each returned `needs_clarification` again (`source=support_agent`). The no-match backstop would also re-ask. → **intent_gap**: the frozen matrix says "nothing matches → clarify" and does not say what happens on a reply.
- Options that are placeholders ("Specific error message from the CMDB sync", "A related ticket number") — **high**, confirmed live. Clicking one sends the placeholder text as the engineer's answer. → patch (prompt: options must be concrete answers that can be sent as-is; [] when free text is needed).
- Dead backstop branch: `handoff.clarification_question` is always empty at step 7, and the LLD row describes it (blind, edge ×2, verification-gap) — **low**, confirmed: a non-empty question returns at the early exit first. → patch (use `NO_MATCH_CLARIFICATION` directly and fix the LLD row).
- Clarification question has no length cap, so a model "answer" could bypass grounding (blind, edge) — **medium**, confirmed by reading the code: only the OUTPUT guard applies. → patch (cap, then `DEFAULT_CLARIFICATION`).
- Named candidates can fall outside `select_evidence`'s top_k and be missing from sources (edge ×2) — **medium**, confirmed by reading: `pinned_ids` holds only `analysis.record_ids`. → patch (pin the ids named in the question and options for this exit).
- 80-character rule: the prompt says "under 80", the code keeps exactly 80, and no boundary test exists (blind, verification-gap) — **low**, confirmed. → patch (prompt "at most 80" plus a test for an 80-character option).
- `App.tsx` option-click wiring and `submit(text?: unknown)` are untested (blind, verification-gap) — **medium**, confirmed: no test imports `App`. → patch (a pure `resolveAsk` helper plus a unit test).
- LLD UI section says option clicks pre-fill the input box, but they send straight away; the example response lacks `clarification_options` (blind, verification-gap) — **low**, confirmed. → patch (doc).
- Option buttons have no group label for screen readers (blind) — **low**. → patch (`role="group"`, `aria-label`).
- Schema test is written in a roundabout way (blind) — **low**. → patch (assert `type` and `items` directly).
- A replaced question drops its valid options and adds no warning; `guarded=True` is shared with the guard path (blind) — **low**, rare (needs an invented id), and the fix adds branches. → rejected.
- Partial findings are ignored when the agent asks (blind) — **false**: skipping the Summary Agent is the frozen approach.
- Option clicks are ignored while a request is pending (blind, edge) — **false**: `AnswerCard` renders only when `!pending`.
- A click overwrites the draft in the input box (edge) — **low**; the draft is cleared on submit anyway. → rejected.
- Duplicate React keys (edge) — **false** in practice: the backend removes duplicate options.
- Agent ends with a free-text question instead of a handoff (edge) — **maybe-false**; if true, **medium**. Settle it by checking traces for `stopped=end_turn` with a question in `free_text`. → defer.
- Eval cases check only `status`; `ambiguous-password-reset` reaches the pre-search classifier, not the agent (confirmed live); no over-asking negatives (blind) — **low** (developer-only); the fix adds runner fields. → rejected, reported to the user as a follow-up.

Review pass 2 (2026-11-09, after loop 1): blind, edge-case and verification-gap layers, plus a live check. Live: CMDB → `needs_clarification` (`source=support_agent`, no placeholder options); the reply → `insufficient_evidence` `not_found_after_reply`; INC-1710282 and "which password reset incidents do we have?" → `answered`.

- Stale reply flag: after "Add details", an unrelated question typed into the input box (or one asked after picking a history item) is still sent as a reply (blind, edge) — **medium**, confirmed by reading `App.tsx`: `replyDraft` is not tied to the text. → patch (keep the original question as reply state; a reply only while the input box text starts with it; clear it on New question, history select and success).
- Option click doesn't set the reply state, so a retry after a failed request goes out as a fresh ask (blind, edge ×2, verification-gap) — **medium**, confirmed: `onAsk` sets only the question. → patch (same reply state, set by `onAsk`).
- `App.tsx` reply-state wiring is untested (verification-gap, blind) — **medium**, confirmed: no test reaches `App` state. → patch (pure reply-state helpers in `askRequest.ts` with unit tests).
- On a reply, a handoff with `evidence_sufficient=true` findings plus a question returns "not found" and throws away a grounded brief (blind, edge) — **medium**, confirmed by reading the orchestrator's reply branch. → patch (on a reply, ignore the question when the evidence is sufficient and findings exist, and answer).
- Option de-duplication is case-sensitive (blind) — **low**, a direct correction. → patch.
- No structured log event for agent clarifications or not-found-after-reply (blind) — **low**, a one-line addition, useful for rate tracking. → patch.
- Architecture memlog says "backstop always NO_MATCH_CLARIFICATION", which conflicts with the reply rule (blind) — **low**, doc. → patch.
- Named candidates not pinned in the working tree (edge, claim) — **false**: `orchestrator.py:203-206` pins `[*analysis.record_ids, *named]`, and `test_candidates_named_in_the_question_are_pinned_in_sources` passes.
- Option click during a pending request overwrites the draft (blind) — **false**: `AnswerCard` renders only when `!pending`.
- `clarification_options` arrives as a string (edge) — **false**: the strict schema enforces an array.
- The spec is missing from the diff (blind) — **false**: the spec exists; implementation artifacts are excluded from the review diff by design.
- The server trusts `clarification_reply` (blind) — **low**: the worst case for an authenticated caller is a search instead of a clarifying question, and the fix adds tokens. → rejected.
- `submit(text?: unknown)` is fragile (blind) — **low**: covered by `resolveAsk` tests. → rejected.
- Original question + option can exceed the length limits (blind, edge) — **low**: needs a question near 4000 characters. → rejected.
- The 400-character cap doesn't stop a short answer in disguise (blind) — **low**: the prompt rules plus the guard are the accepted approach. → rejected.
- Candidates named by bare number or SOP title are not pinned; invented SOP titles are not checked (blind, edge) — **low**: same id-only rule as findings; rare when top_k is 8. → rejected.
- `DEFAULT_CLARIFICATION` wording after a search; pinning happens before the guard (blind) — **low**, cosmetic. → rejected.
- A reply with no evidence and no question gets the generic empty-evidence message, not `not_found_after_reply` (edge) — **low**: same status and meaning. → rejected.
- A reply can still return `blocked`/`refused` (edge, claim) — **low**: exceptional exits; the "never `needs_clarification`" rule holds. → rejected.
- Weak `never_hands_off` test; duplicate assertion in the AnswerCard test (blind) — **low**, cosmetic. → rejected.
- carried: eval cases check status only, no over-asking negatives — **low**. → rejected (follow-up for the user).
- carried: agent ends with a free-text question instead of a handoff — **maybe-false** → deferred.

## Verification

**Commands:**
- `uv run pytest -q` -- expected: all pass
- `uv run ruff check src tests` -- expected: clean
- `cd ui && npm test && npm run typecheck` -- expected: pass

**Manual checks (if no CLI):**
- Live app: "show me the incidents related to CMDB" → `needs_clarification` (`source=support_agent`) with concrete options or none; picking an option → `insufficient_evidence` "not found", not another question; "What is INC-1710282 about?" → `answered`.
