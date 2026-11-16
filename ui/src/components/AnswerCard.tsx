import { useMemo, useState } from "react";
import { sendFeedback } from "../api";
import { STATUS, renderAnswer } from "../format";
import type { AgentAnswer } from "../types";
import { StatusBar } from "./StatusBar";

interface Props {
  answer: AgentAnswer;
  onCite: (n: number) => void;
  /** Pre-fill the composer for a free-text clarification reply ("Add details to my question"). */
  onFollowUp: (text: string) => void;
  /** Ask this text straight away as a clarification reply (an option). Falls back to onFollowUp when not given. */
  onAsk?: (text: string) => void;
}

export function AnswerCard({ answer, onCite, onFollowUp, onAsk }: Props) {
  const html = useMemo(() => renderAnswer(answer.answer_markdown || ""), [answer.answer_markdown]);
  const status = STATUS[answer.status] ?? STATUS.error;

  return (
    <section className={`card answer answer--${status.tone}`}>
      <p className="answer__q">{answer.question}</p>
      <StatusBar answer={answer} />

      {answer.warnings.length > 0 && (
        <ul className="notice notice--warn">
          {answer.warnings.map((w) => (
            <li key={w}>{w}</li>
          ))}
        </ul>
      )}

      <Clarify answer={answer} onFollowUp={onFollowUp} onAsk={onAsk} />

      <div
        className="prose"
        // Sanitised in renderAnswer (DOMPurify).
        dangerouslySetInnerHTML={{ __html: html }}
        onClick={(e) => {
          const el = (e.target as HTMLElement).closest<HTMLElement>("[data-cite]");
          if (el?.dataset.cite) onCite(Number(el.dataset.cite));
        }}
      />

      <Feedback key={answer.request_id} requestId={answer.request_id} />
    </section>
  );
}

/** Follow-up text for a clarification reply: the original question plus the engineer's detail. */
export function followUpText(question: string, detail = ""): string {
  return `${question}\n\n${detail}`;
}

// No hooks, so tests can call it as a function and inspect the returned elements.
export function Clarify({ answer, onFollowUp, onAsk }: Pick<Props, "answer" | "onFollowUp" | "onAsk">) {
  if (answer.status !== "needs_clarification" || !answer.clarification_question) return null;
  const options = answer.clarification_options ?? [];
  return (
    <div className="clarify">
      <strong>The assistant needs more detail</strong>
      <p>{answer.clarification_question}</p>
      {options.length > 0 && (
        <div className="clarify__options" role="group" aria-label="Suggested answers">
          {options.map((opt) => (
            <button key={opt} type="button" className="btn btn--soft clarify__option" onClick={() => (onAsk ?? onFollowUp)(followUpText(answer.question, opt))}>
              {opt}
            </button>
          ))}
        </div>
      )}
      <button type="button" className="btn btn--soft" onClick={() => onFollowUp(followUpText(answer.question))}>
        Add details to my question
      </button>
    </div>
  );
}

function Feedback({ requestId }: { requestId: string }) {
  const [rating, setRating] = useState<"up" | "down" | null>(null);
  const [comment, setComment] = useState("");
  const [state, setState] = useState<"idle" | "sending" | "sent" | "failed">("idle");
  const [commentSent, setCommentSent] = useState(false);

  const submit = async (r: "up" | "down", text?: string) => {
    setRating(r);
    setState("sending");
    try {
      await sendFeedback(requestId, r, text);
      setState("sent");
      if (text) setCommentSent(true);
    } catch {
      setState("failed");
    }
  };

  // A thumbs-down stays open so the engineer can say what was wrong.
  if (state === "sent" && (rating === "up" || commentSent)) {
    return <p className="feedback muted small">Thanks for the feedback.</p>;
  }

  return (
    <div className="feedback">
      <span className="muted small">Was this helpful?</span>
      <button type="button" className={`icon-btn ${rating === "up" ? "is-on" : ""}`} aria-label="Helpful" onClick={() => submit("up")}>
        👍
      </button>
      <button type="button" className={`icon-btn ${rating === "down" ? "is-on" : ""}`} aria-label="Not helpful" onClick={() => submit("down")}>
        👎
      </button>
      {rating === "down" && (
        <form
          className="feedback__form"
          onSubmit={(e) => {
            e.preventDefault();
            void submit("down", comment);
          }}
        >
          <input value={comment} onChange={(e) => setComment(e.target.value)} placeholder="What was wrong or missing?" maxLength={2000} />
          <button type="submit" className="btn btn--soft" disabled={!comment.trim() || state === "sending"}>
            Send
          </button>
        </form>
      )}
      {state === "failed" && <span className="small text-bad">Couldn’t send feedback.</span>}
    </div>
  );
}
