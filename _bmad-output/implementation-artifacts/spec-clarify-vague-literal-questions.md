---
title: 'Clarify vague questions that look literal'
type: 'bugfix'
created: '2026-11-08'
status: 'done'
route: 'oneshot'
baseline_commit: 'NO_VCS'
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** When an engineer's question is unclear, the assistant should ask a clarifying question so they can ask again. This works end to end for questions that reach the classifier (Support Agent early outcome → guarded question → UI "Add details to my question"). But the deterministic gate (`route_intent`) puts vague single-pattern questions on the rules route ("it's not working", "getting an error", "app is down", "server slow", "system crashed", "how do I fix it", "the website is down"). They are never clarified and run a full Opus search.

**Approach:**
- Literal rule (a) also requires a **subject**: after removing ticket-ref spans, `INTENT_PATTERNS` matches and a fixed list of generic/stop words (it, app, application, system, server, service, site, website, issue, problem, error, not, working, getting, how, fix, please, …), at least one word of 2+ characters must remain. Otherwise route `llm` with reason `no-subject`. Precedence: after cue/time, before no-pattern/multi-pattern/single-pattern.
- Tighten `INTENT_CLASSIFIER_SYSTEM`: vague means no specifically named service/application/host/error and no ticket ref; generic words (app, system, server, website, it) do not count. The clarification question asks for the missing specifics (which service or app, the exact error, when it started, or a ticket number).
- Behaviour when the classifier fails or the kill switch is off is unchanged: search proceeds. The 13 eval routes stay unchanged.
- Add route tests (the vague examples → `llm`/`no-subject`; negatives such as "SAP is down", "db is slow", "error 503 on login page", "Outlook is slow for the finance team" stay rules), an Orchestrator test ("app is down" + a classifier clarification reply → needs_clarification, trace step, no Support Agent Opus request), and 3 vague eval cases (route llm, clarify true). Update AD-21 and the memlog.

</frozen-after-approval>

## Implementation Notes
- Gate: `GENERIC_WORDS` + `_has_subject()` in `retrieval/query_analyzer.py`; `route_intent` returns `llm`/`no-subject` after the cue/time checks when there are no ticket refs and no subject. A ticket ref counts as a subject. This follows the Intent's definition of vague ("…and no ticket ref"); reading the Approach's "after removing ticket-ref spans" literally would have sent "INC-10234 is failing" to the classifier.
- Prompt: `INTENT_CLASSIFIER_SYSTEM` needs_clarification guidance tightened (generic words don't name a service; ask for service/app, exact error, start time or ticket number), with vague and specific examples.
- Tests: 11 new route cases (7 vague → no-subject, 4 specific stay rules), plus 2 Orchestrator tests ("app is down" → clarification with no Opus request; classifier failure → search proceeds). Eval: 3 vague cases (route llm, clarify true). 127 tests pass; ruff clean; eval routes 16/16.
- Docs: AD-21 gate description and reason precedence updated; memlog entry added.
- No UI or API change was needed: the clarification reply path (status needs_clarification, clarification_question, "Add details to my question" button) already exists.

## Review Triage Log

- Error codes (4xx/5xx) stripped with the TROUBLESHOOT pattern, so "getting a 404" was subject-less — **medium**, confirmed by running it; patched: an HTTP code counts as a subject (test rows added).
- Apostrophe entries in GENERIC_WORDS never matched ("it didn't work, error" took the rules route) — **medium**, confirmed; patched: apostrophes (straight and curly) are stripped before tokenizing and the contracted forms added.
- Missing filler words ("users are getting an error", "i am getting errors" took the rules route) — **low**, confirmed; patched (direct data addition: am, ok, today, everyone, users, asap, urgent, …).
- Redaction placeholders counted as subjects ("[REDACTED_EMAIL] getting an error") — **low**, confirmed via `redact()` output; patched: `redacted*` tokens are ignored.
- New tests cover only positive cases — **low**; patched with negative and edge rows (contractions, curly apostrophe, punctuation, placeholder, codes).
- Eval adds only llm-route cases — **low**; patched with 3 rules-route negatives ("SAP is down", "error 503 on login page", "db is slow"). Route checks 19/19.
- ADR omits the cost/behaviour trade-off and that the GENERIC_WORDS list needs maintaining — **low**; patched with an AD-21 bullet.
- Three vagueness checks with different tokenizers — **low**, rejected: a dev-only refactor with no user-facing defect shown; unifying adds complexity.
- Precedence relabels some no-pattern questions as no-subject — **false**: the precedence (no-subject before no-pattern) is the frozen intent, and the docstring states it.
- Integration test uses a stubbed classifier only — **false** as a defect here: model behaviour is covered by the live eval already tracked in deferred-work.md.
- Persona example "error 503 on the login page" disagrees with the gate — **false** after the HTTP-code patch: that question and "getting error 500" now stay literal.
