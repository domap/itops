import { useEffect, useRef } from "react";

const EXAMPLES = [
  "Store iPads are not receiving email. How was this fixed before?",
  "User locked out after a password reset. What should I check?",
  "Why did a monitoring alert fire when the server was healthy?",
  "What is INC-1710282 about?",
];

const MAX_CHARS = 4000;

interface Props {
  value: string;
  onChange: (v: string) => void;
  onSubmit: () => void;
  onCancel: () => void;
  busy: boolean;
  compact: boolean;
}

export function Composer({ value, onChange, onSubmit, onCancel, busy, compact }: Props) {
  const ref = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 240)}px`;
  }, [value]);

  const canSend = value.trim().length > 0 && value.length <= MAX_CHARS && !busy;

  return (
    <div className={`composer ${compact ? "composer--compact" : ""}`}>
      <div className="composer__box">
        <textarea
          ref={ref}
          value={value}
          rows={compact ? 1 : 3}
          placeholder="Describe the issue, paste an error, or ask about a ticket (e.g. INC-1709149)…"
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && canSend) {
              e.preventDefault();
              onSubmit();
            }
          }}
          aria-label="Your question"
          autoFocus
        />
        <div className="composer__bar">
          <span className={`composer__count ${value.length > MAX_CHARS ? "is-over" : ""}`}>
            {value.length > 0 ? `${value.length.toLocaleString()} / ${MAX_CHARS.toLocaleString()}` : "⌘ + Enter to send"}
          </span>
          {busy ? (
            <button type="button" className="btn btn--ghost" onClick={onCancel}>
              Stop
            </button>
          ) : (
            <button type="button" className="btn btn--primary" onClick={onSubmit} disabled={!canSend}>
              Ask
              <svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true">
                <path d="M5 12h14M13 6l6 6-6 6" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
            </button>
          )}
        </div>
      </div>
      {!compact && (
        <div className="examples">
          {EXAMPLES.map((q) => (
            <button key={q} type="button" className="chip" onClick={() => onChange(q)} disabled={busy}>
              {q}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
