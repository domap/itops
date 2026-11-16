import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, AuthInterrupted, ask, health } from "./api";
import { HISTORY_KEY, getAuthProvider, signOutUser } from "./auth/session";
import { AnswerCard } from "./components/AnswerCard";
import { Composer } from "./components/Composer";
import { Details } from "./components/Details";
import { History } from "./components/History";
import { Loading } from "./components/Loading";
import { clearReply, replyAfterAsk, resolveAsk, startReply, type ReplyTo } from "./askRequest";
import { getConfig } from "./config";
import type { HistoryItem } from "./types";

const STORE_KEY = HISTORY_KEY;
const MAX_HISTORY = 30;

function loadHistory(): HistoryItem[] {
  try {
    const items: unknown = JSON.parse(localStorage.getItem(STORE_KEY) ?? "[]");
    if (!Array.isArray(items)) return [];
    // Drop entries saved by an older version of the UI that no longer match the current shape.
    return items.filter(
      (h): h is HistoryItem =>
        !!h && typeof h.id === "string" && typeof h.question === "string" &&
        (typeof h.error === "string" || (!!h.answer && Array.isArray(h.answer.sources) && Array.isArray(h.answer.trace))),
    );
  } catch {
    return [];
  }
}

function UserArea() {
  const provider = getAuthProvider();
  if (!getConfig().authEnabled || !provider) {
    return (
      <span className="auth-badge" title="config.json has authEnabled: false">
        Local mode – sign-in off
      </span>
    );
  }
  const name = provider.userName();
  return (
    <div className="user">
      {name && <span className="user__name">{name}</span>}
      <button type="button" className="btn btn--soft btn--sm" onClick={() => signOutUser(provider)}>
        Sign out
      </button>
    </div>
  );
}

export default function App() {
  const [question, setQuestion] = useState("");
  // The original question of the clarification being answered ("Add details" or an option click), or null.
  const [replyTo, setReplyTo] = useState<ReplyTo>(null);
  const [history, setHistory] = useState<HistoryItem[]>(loadHistory);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  const [backend, setBackend] = useState<"up" | "down" | "checking">("checking");
  const [focusCite, setFocusCite] = useState<{ id: string; n: number; nonce: number } | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    try {
      localStorage.setItem(STORE_KEY, JSON.stringify(history.slice(0, MAX_HISTORY)));
    } catch {
      // Storage full or disabled: history still works for this session.
    }
  }, [history]);


  useEffect(() => {
    const check = async () => setBackend((await health()) ? "up" : "down");
    void check();
    const t = setInterval(check, 15_000);
    return () => clearInterval(t);
  }, []);

  const active = history.find((h) => h.id === activeId) ?? null;

  // `text` asks that text directly as a clarification reply (an option click); otherwise the composer's
  // question is asked. The composer's button passes its click event, so only a string counts (resolveAsk).
  const submit = useCallback(async (text?: unknown) => {
    const req = resolveAsk(text, question, replyTo);
    if (!req || pending) return;
    const q = req.question;
    const id = crypto.randomUUID();
    const controller = new AbortController();
    abortRef.current = controller;
    setPending(q);
    setActiveId(null);
    try {
      const answer = await ask(q, controller.signal, { clarificationReply: req.clarificationReply });
      setHistory((h) => [{ id, question: q, askedAt: new Date().toISOString(), answer }, ...h].slice(0, MAX_HISTORY));
      setActiveId(id);
      setQuestion("");
      setReplyTo((r) => replyAfterAsk(r, true));
    } catch (err) {
      // AuthInterrupted: a sign-in redirect or an auth screen took over; nothing to record.
      if ((err as Error).name !== "AbortError" && !(err instanceof AuthInterrupted)) {
        const message = err instanceof ApiError ? err.message : "Unexpected error.";
        setHistory((h) => [{ id, question: q, askedAt: new Date().toISOString(), error: message }, ...h].slice(0, MAX_HISTORY));
        setActiveId(id);
      }
    } finally {
      setPending(null);
      abortRef.current = null;
    }
  }, [question, replyTo, pending]);

  const reset = () => {
    abortRef.current?.abort();
    setActiveId(null);
    setQuestion("");
    setReplyTo(clearReply());
  };

  const showWelcome = !pending && !active;

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="brand__logo" aria-hidden="true">
            <svg viewBox="0 0 24 24" width="18" height="18">
              <path d="M5 12.5l4.5 4.5L19 7.5" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </span>
          <div>
            <h1>IT Ops Assistant</h1>
            <p>Answers from Ivanti incidents, problems, changes and SOPs, with sources</p>
          </div>
        </div>
        <div className="topbar__end">
          <span className={`health health--${backend}`} title="Backend status">
            <span className="health__dot" />
            {backend === "up" ? "Backend connected" : backend === "down" ? "Backend offline" : "Checking…"}
          </span>
          <UserArea />
        </div>
      </header>

      <div className="layout">
        <History
          items={history}
          activeId={activeId}
          onSelect={(id) => {
            if (pending) return;
            setActiveId(id);
            setReplyTo(clearReply());
          }}
          onNew={reset}
          onClear={() => {
            setHistory([]);
            setActiveId(null);
          }}
        />

        <main className="main">
          {showWelcome && (
            <div className="hero">
              <h2>What’s going wrong?</h2>
              <p className="muted">
                Describe a symptom, paste an alert, or name a ticket. The assistant searches past incidents and runbooks, then writes an answer
                where every claim links to its source.
              </p>
            </div>
          )}

          <Composer
            value={question}
            onChange={setQuestion}
            onSubmit={submit}
            onCancel={() => abortRef.current?.abort()}
            busy={pending !== null}
            compact={!showWelcome}
          />

          {pending && <Loading question={pending} />}

          {!pending && active?.error && (
            <section className="card error-card">
              <p className="answer__q">{active.question}</p>
              <h3>Couldn’t get an answer</h3>
              <p>{active.error}</p>
              <button type="button" className="btn btn--soft" onClick={() => setQuestion(active.question)}>
                Try again
              </button>
            </section>
          )}

          {!pending && active?.answer && (
            <div className="result" key={active.id}>
              <AnswerCard
                answer={active.answer}
                onCite={(n) => setFocusCite({ id: active.id, n, nonce: Date.now() })}
                onFollowUp={(t) => {
                  setQuestion(t);
                  setReplyTo(startReply(active.answer?.question ?? ""));
                }}
                onAsk={(t) => {
                  setQuestion(t);
                  setReplyTo(startReply(active.answer?.question ?? ""));
                  void submit(t);
                }}
              />
              {/* A citation click only applies to the answer it was made on. */}
              <Details answer={active.answer} focusCite={focusCite?.id === active.id ? focusCite : null} />
            </div>
          )}
        </main>
      </div>
    </div>
  );
}
