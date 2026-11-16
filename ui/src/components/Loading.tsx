import { useEffect, useState } from "react";

// The API answers in one response, so these stages are paced estimates of the agent pipeline.
const STAGES = [
  { label: "Understanding the question", after: 0 },
  { label: "Searching Ivanti, Confluence and SharePoint", after: 900 },
  { label: "Ranking and selecting evidence", after: 2600 },
  { label: "Writing a cited answer", after: 4500 },
  { label: "Checking every claim against its source", after: 9000 },
];

export function Loading({ question }: { question: string }) {
  const [elapsed, setElapsed] = useState(0);

  useEffect(() => {
    const start = performance.now();
    const t = setInterval(() => setElapsed(performance.now() - start), 200);
    return () => clearInterval(t);
  }, []);

  const current = STAGES.reduce((acc, s, i) => (elapsed >= s.after ? i : acc), 0);

  return (
    <section className="card loading" aria-live="polite">
      <p className="loading__q">“{question}”</p>
      <ol className="stages">
        {STAGES.map((s, i) => (
          <li key={s.label} className={i < current ? "is-done" : i === current ? "is-active" : ""}>
            <span className="stages__dot" />
            {s.label}
          </li>
        ))}
      </ol>
      <div className="skeleton">
        <span style={{ width: "92%" }} />
        <span style={{ width: "78%" }} />
        <span style={{ width: "85%" }} />
        <span style={{ width: "40%" }} />
      </div>
      <p className="muted small">{(elapsed / 1000).toFixed(1)} s</p>
    </section>
  );
}
