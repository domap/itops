- source_spec: `_bmad-output/implementation-artifacts/spec-llm-intent-classifier.md`
  summary: The intent classifier alone can turn a regex-accepted, specific question into a clarification request (needs_clarification = regex OR model).
  evidence: maybe-false (would be medium). Settle by running eval/run_intent_eval.py with live Bedrock and checking clarify=false cases (e.g. outlook-slow) plus a sample of real questions; if over-asking appears, require regex intent general or service and symptom both null.
- source_spec: `_bmad-output/implementation-artifacts/spec-llm-intent-classifier.md`
  summary: The Support Agent persona does not explain the new query_analysis hints (in_scope=false, suggested_skills, secondary_intents), so the agent might decline or over-weight them.
  evidence: maybe-false (would be medium). Settle with a live Support Agent run on a question hinted in_scope=false; if it declines, add a principle that hints guide but never stop searching.
- source_spec: `_bmad-output/implementation-artifacts/spec-entra-sso-with-bypass.md`
  summary: Question history in localStorage (fixed key) can be shown to a different account that signs in on the same browser without an explicit sign-out.
  evidence: maybe-false (would be medium). Settle by testing an account switch via Entra session expiry on a shared browser; fix by keying history to the account oid or moving it to sessionStorage (AD-18).
- source_spec: `_bmad-output/implementation-artifacts/spec-agent-driven-clarification.md`
  summary: Handle a Support Agent that ends with a free-text clarifying question instead of calling the handoff (today it goes to the Summary Agent as the brief).
  evidence: maybe-false (if true, medium). Settle it by checking live traces for `support_agent_done stopped=end_turn` whose free_text is a question.
- source_spec: `_bmad-output/implementation-artifacts/spec-consistent-query-routing.md`
  summary: "RFC 7231" (protocol spec numbers) is parsed as change request CHG-7231 by ivanti._SHORT_RE and now routes rules/refs.
  evidence: Pre-existing ref parsing; surfaced in review of the routing fix. Needs a context rule for RFC numbers in protocol questions.
