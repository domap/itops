// Decides what the UI asks and whether it is a reply to a clarification (spec: agent-driven clarification).
// Pure, so it can be unit-tested without React. App keeps `replyTo`: the original question being clarified.

export interface AskRequest {
  question: string;
  /** The engineer is answering a clarification: the backend never asks again (one round only). */
  clarificationReply: boolean;
}

/** Reply state: the original question of the clarification being answered, or null. */
export type ReplyTo = string | null;

/** "Add details to my question" or an option click: later asks that extend this question are replies. */
export function startReply(originalQuestion: string): ReplyTo {
  return originalQuestion.trim() || null;
}

/** A question is a reply only while it still starts with the clarified question (not after unrelated edits). */
export function isReply(question: string, replyTo: ReplyTo): boolean {
  return replyTo !== null && question.trim().startsWith(replyTo);
}

/**
 * `text` is a string only when a clarification option was clicked (it is "original question\n\noption"), so it
 * is always a reply. Anything else (e.g. the composer button's click event) asks the composer's text, which is a
 * reply only while it starts with `replyTo`. Returns null when there is nothing to ask.
 */
export function resolveAsk(text: unknown, composer: string, replyTo: ReplyTo): AskRequest | null {
  const fromOption = typeof text === "string";
  const question = (fromOption ? text : composer).trim();
  if (!question) return null;
  return { question, clarificationReply: fromOption || isReply(question, replyTo) };
}

/** After an ask: cleared on success; kept on error so a resend ("Try again") is still a reply. */
export function replyAfterAsk(replyTo: ReplyTo, succeeded: boolean): ReplyTo {
  return succeeded ? null : replyTo;
}

/** "New question" or selecting a history item ends the reply. */
export function clearReply(): ReplyTo {
  return null;
}
