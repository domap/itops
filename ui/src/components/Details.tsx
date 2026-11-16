import { useEffect, useMemo, useRef, useState } from "react";
import { DOC_TYPE, fmtDate, fmtMs, fmtNumber, humanize } from "../format";
import type { AgentAnswer, Citation, SearchHit } from "../types";

type Tab = "sources" | "trace" | "quality" | "raw";

interface Props {
  answer: AgentAnswer;
  focusCite: { n: number; nonce: number } | null;
}

export function Details({ answer, focusCite }: Props) {
  const [tab, setTab] = useState<Tab>("sources");

  useEffect(() => {
    if (focusCite) setTab("sources");
  }, [focusCite]);

  const tabs: { id: Tab; label: string; count?: number }[] = [
    { id: "sources", label: "Sources", count: answer.sources.length },
    { id: "trace", label: "Agent trace", count: answer.trace.length },
    { id: "quality", label: "Quality & usage" },
    { id: "raw", label: "JSON" },
  ];

  return (
    <section className="card details">
      <div className="tabs" role="tablist">
        {tabs.map((t) => (
          <button key={t.id} type="button" role="tab" aria-selected={tab === t.id} className={`tab ${tab === t.id ? "is-active" : ""}`} onClick={() => setTab(t.id)}>
            {t.label}
            {t.count != null && <span className="tab__count">{t.count}</span>}
          </button>
        ))}
      </div>
      <div className="tabpanel">
        {tab === "sources" && <Sources answer={answer} focus={focusCite} />}
        {tab === "trace" && <Trace answer={answer} />}
        {tab === "quality" && <Quality answer={answer} />}
        {tab === "raw" && <Raw answer={answer} />}
      </div>
    </section>
  );
}

/* ---------------- Sources + citations ---------------- */

function Sources({ answer, focus }: { answer: AgentAnswer; focus: Props["focusCite"] }) {
  const byIndex = useMemo(() => {
    const m = new Map<number, Citation[]>();
    for (const c of answer.citations) m.set(c.index, [...(m.get(c.index) ?? []), c]);
    return m;
  }, [answer.citations]);

  const refs = useRef<Record<number, HTMLElement | null>>({});
  const [flash, setFlash] = useState<number | null>(null);

  useEffect(() => {
    if (!focus) return;
    const el = refs.current[focus.n];
    el?.scrollIntoView({ behavior: "smooth", block: "center" });
    setFlash(focus.n);
    const t = setTimeout(() => setFlash(null), 1600);
    return () => clearTimeout(t);
  }, [focus]);

  if (answer.sources.length === 0) return <Empty text="No sources were retrieved for this question." />;

  const maxScore = Math.max(...answer.sources.map((s) => s.relevance ?? s.score), 0.0001);

  return (
    <ol className="sources">
      {answer.sources.map((hit, i) => (
        <SourceCard
          key={hit.doc.chunk_id}
          n={i + 1}
          hit={hit}
          citations={byIndex.get(i + 1) ?? []}
          maxScore={maxScore}
          flash={flash === i + 1}
          refEl={(el) => (refs.current[i + 1] = el)}
        />
      ))}
    </ol>
  );
}

function SourceCard({
  n,
  hit,
  citations,
  maxScore,
  flash,
  refEl,
}: {
  n: number;
  hit: SearchHit;
  citations: Citation[];
  maxScore: number;
  flash: boolean;
  refEl: (el: HTMLElement | null) => void;
}) {
  const [open, setOpen] = useState(false);
  const d = hit.doc;
  const score = hit.relevance ?? hit.score;
  const cited = citations.length > 0;

  return (
    <li ref={refEl} className={`source ${cited ? "is-cited" : ""} ${flash ? "is-flash" : ""}`}>
      <div className="source__head">
        <span className="source__n">{n}</span>
        <div className="source__title">
          <div className="source__tags">
            <span className={`tag tag--${d.doc_type}`}>{DOC_TYPE[d.doc_type] ?? d.doc_type}</span>
            {d.record_id && <code className="rid">{d.record_id}</code>}
            {cited && <span className="tag tag--cited">Cited</span>}
            {hit.stale && <span className="tag tag--stale" title="Not updated for a long time">Possibly outdated</span>}
          </div>
          {d.url ? (
            <a href={d.url} target="_blank" rel="noreferrer" className="source__name">
              {d.title}
            </a>
          ) : (
            <span className="source__name">{d.title}</span>
          )}
        </div>
        <div className="score" title={`Score ${score.toFixed(3)}`}>
          <span className="score__bar">
            <i style={{ width: `${Math.max(6, (score / maxScore) * 100)}%` }} />
          </span>
          <span className="score__num">{score.toFixed(2)}</span>
        </div>
      </div>

      <dl className="facts">
        {d.service && <Fact k="Service" v={d.service} />}
        {d.category && <Fact k="Category" v={d.category} />}
        {d.priority && <Fact k="Priority" v={/^\d+$/.test(d.priority) ? `P${d.priority}` : d.priority} />}
        {d.status && <Fact k="Status" v={humanize(d.status)} />}
        {d.owner_team && <Fact k="Team" v={d.owner_team} />}
        <Fact k="Updated" v={fmtDate(d.updated_at)} />
        <Fact k="Source" v={humanize(d.source_system)} />
      </dl>

      <div className="matched">
        {hit.matched_by.map((m) => (
          <span key={m} className="chip chip--xs">
            {m === "bm25" ? `keyword #${hit.lexical_rank ?? "–"}` : m === "knn" ? `semantic #${hit.vector_rank ?? "–"}` : m}
          </span>
        ))}
      </div>

      {citations.map((c, i) => (
        <blockquote key={i} className="quote">
          {c.cited_text}
        </blockquote>
      ))}

      <button type="button" className="linkish" onClick={() => setOpen((o) => !o)}>
        {open ? "Hide record text" : "Show record text"}
      </button>
      {open && <pre className="body">{d.body}</pre>}
    </li>
  );
}

function Fact({ k, v }: { k: string; v: string }) {
  return (
    <div>
      <dt>{k}</dt>
      <dd>{v}</dd>
    </div>
  );
}

/* ---------------- Trace ---------------- */

const AGENT_TONE: Record<string, string> = {
  Orchestrator: "a1",
  "Support Agent": "a2",
  "Summary Agent": "a3",
};

function Trace({ answer }: { answer: AgentAnswer }) {
  if (answer.trace.length === 0) return <Empty text="No trace was returned." />;
  return (
    <ol className="timeline">
      {answer.trace.map((s, i) => (
        <li key={i} className={`step step--${AGENT_TONE[s.agent] ?? "a1"} ${s.error ? "is-error" : ""}`}>
          <span className="step__dot" />
          <div className="step__body">
            <div className="step__head">
              <span className="step__agent">{s.agent}</span>
              <span className="step__action">{humanize(s.action)}</span>
              {s.skill && <span className="chip chip--xs">{s.skill}</span>}
              {s.results != null && <span className="chip chip--xs">{s.results} results</span>}
              {s.error && <span className="tag tag--bad">error</span>}
            </div>
            {s.detail && <p className="step__detail">{s.detail}</p>}
          </div>
        </li>
      ))}
    </ol>
  );
}

/* ---------------- Quality: grounding, latency, tokens ---------------- */

function Quality({ answer }: { answer: AgentAnswer }) {
  const g = answer.grounding;
  const lat = Object.entries(answer.latency_ms ?? {});
  const total = lat.reduce((a, [, v]) => a + v, 0) || 1;
  const u = answer.usage ?? {};

  return (
    <div className="quality">
      <div className="panel">
        <h4>Grounding check</h4>
        {g ? (
          <>
            <div className="gauge">
              <div className="gauge__ring" style={{ ["--p" as string]: `${Math.round(g.citation_coverage * 100)}` }}>
                <span>{Math.round(g.citation_coverage * 100)}%</span>
              </div>
              <div>
                <p className={g.passed ? "text-good" : "text-bad"}>
                  <strong>{g.passed ? "Passed" : "Did not pass"}</strong>
                </p>
                <p className="muted small">Share of answer sentences backed by a citation.</p>
              </div>
            </div>
            {g.reasons.length > 0 && (
              <ul className="list">
                {g.reasons.map((r) => (
                  <li key={r}>{r}</li>
                ))}
              </ul>
            )}
            {g.uncited_sentences.length > 0 && (
              <>
                <h5>Sentences without a citation</h5>
                <ul className="list list--quote">
                  {g.uncited_sentences.map((s) => (
                    <li key={s}>{s}</li>
                  ))}
                </ul>
              </>
            )}
            {g.unknown_record_ids.length > 0 && (
              <p className="small">
                Record ids not found in sources: {g.unknown_record_ids.map((id) => <code key={id}>{id} </code>)}
              </p>
            )}
          </>
        ) : (
          <p className="muted">No grounding report (no model-written answer to check).</p>
        )}
      </div>

      <div className="panel">
        <h4>Where the time went</h4>
        <div className="stack">
          {lat.map(([k, v], i) => (
            <i key={k} className={`seg seg--${i % 4}`} style={{ flexGrow: Math.max(v, total * 0.02) }} title={`${humanize(k)}: ${fmtMs(v)}`} />
          ))}
        </div>
        <ul className="legend">
          {lat.map(([k, v], i) => (
            <li key={k}>
              <i className={`seg seg--${i % 4}`} /> {humanize(k)} <span className="muted">{fmtMs(v)}</span>
            </li>
          ))}
        </ul>
      </div>

      <div className="panel">
        <h4>Model usage</h4>
        <dl className="stats">
          <Stat k="Model calls" v={fmtNumber(u.calls)} />
          <Stat k="Input tokens" v={fmtNumber(u.input_tokens)} />
          <Stat k="Output tokens" v={fmtNumber(u.output_tokens)} />
          <Stat k="Cache reads" v={fmtNumber(u.cache_read_input_tokens)} />
          <Stat k="Cache writes" v={fmtNumber(u.cache_creation_input_tokens)} />
        </dl>
      </div>
    </div>
  );
}

function Stat({ k, v }: { k: string; v: string }) {
  return (
    <div>
      <dt>{k}</dt>
      <dd>{v}</dd>
    </div>
  );
}

/* ---------------- Raw ---------------- */

function Raw({ answer }: { answer: AgentAnswer }) {
  const json = useMemo(() => JSON.stringify(answer, null, 2), [answer]);
  const [copied, setCopied] = useState(false);
  return (
    <div className="raw">
      <button
        type="button"
        className="btn btn--soft raw__copy"
        onClick={() => {
          void navigator.clipboard.writeText(json);
          setCopied(true);
          setTimeout(() => setCopied(false), 1200);
        }}
      >
        {copied ? "Copied" : "Copy JSON"}
      </button>
      <pre>{json}</pre>
    </div>
  );
}

function Empty({ text }: { text: string }) {
  return <p className="empty">{text}</p>;
}
