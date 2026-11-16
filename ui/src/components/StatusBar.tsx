import { useState } from "react";
import { CONFIDENCE, STATUS, fmtMs } from "../format";
import type { AgentAnswer } from "../types";

export function StatusBar({ answer }: { answer: AgentAnswer }) {
  const status = STATUS[answer.status] ?? STATUS.error;
  const conf = CONFIDENCE[answer.confidence] ?? CONFIDENCE.none;
  const total = Object.values(answer.latency_ms ?? {}).reduce((a, b) => a + b, 0);
  const [copied, setCopied] = useState(false);

  return (
    <div className="statusbar">
      <span className={`pill pill--${status.tone}`} title={status.hint}>
        <span className="pill__dot" />
        {status.label}
      </span>

      <span className="meta" title="How strongly the sources support the answer">
        <span className="meta__label">Confidence</span>
        <span className={`bars bars--${conf.tone}`} aria-label={`Confidence ${conf.label}`}>
          {[1, 2, 3].map((i) => (
            <i key={i} className={i <= conf.level ? "on" : ""} />
          ))}
        </span>
        <span>{conf.label}</span>
      </span>

      <span className="meta">
        <span className="meta__label">Sources</span>
        {answer.sources.length}
      </span>

      <span className="meta">
        <span className="meta__label">Time</span>
        {fmtMs(total)}
      </span>

      <button
        type="button"
        className="meta meta--btn"
        title="Copy request id"
        onClick={() => {
          void navigator.clipboard.writeText(answer.request_id);
          setCopied(true);
          setTimeout(() => setCopied(false), 1200);
        }}
      >
        <span className="meta__label">Request</span>
        <code>{copied ? "copied" : answer.request_id.slice(0, 8)}</code>
      </button>
    </div>
  );
}
