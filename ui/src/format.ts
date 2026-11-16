import DOMPurify from "dompurify";
import { marked } from "marked";
import type { AnswerStatus, DocType } from "./types";

export type Tone = "good" | "info" | "warn" | "bad" | "neutral";

export const STATUS: Record<AnswerStatus, { label: string; tone: Tone; hint: string }> = {
  answered: { label: "Answered", tone: "good", hint: "Answer is backed by cited sources." },
  needs_clarification: { label: "Needs clarification", tone: "info", hint: "The assistant needs a bit more detail." },
  insufficient_evidence: {
    label: "Insufficient evidence",
    tone: "warn",
    hint: "Related records were found, but not enough to give a supported answer.",
  },
  refused: { label: "Declined", tone: "bad", hint: "The model declined this request." },
  blocked: { label: "Blocked", tone: "bad", hint: "The request was blocked by a guardrail." },
  error: { label: "Error", tone: "bad", hint: "Something went wrong while answering." },
};

export const CONFIDENCE: Record<string, { label: string; level: number; tone: Tone }> = {
  high: { label: "High", level: 3, tone: "good" },
  medium: { label: "Medium", level: 2, tone: "info" },
  low: { label: "Low", level: 1, tone: "warn" },
  none: { label: "None", level: 0, tone: "neutral" },
};

export const DOC_TYPE: Record<DocType, string> = {
  incident: "Incident",
  problem: "Problem",
  change: "Change",
  sop: "SOP",
};

export function fmtMs(ms: number | undefined): string {
  if (ms == null) return "–";
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(ms < 10_000 ? 1 : 0)} s`;
}

export function fmtDate(iso: string | null | undefined): string {
  if (!iso) return "–";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}

export function fmtNumber(n: number | undefined): string {
  return n == null ? "–" : n.toLocaleString();
}

export function humanize(s: string | null | undefined): string {
  if (!s) return "–";
  return s.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

/** Markdown -> sanitised HTML, with [n] citation markers turned into clickable chips. */
export function renderAnswer(markdown: string): string {
  const html = marked.parse(markdown, { async: false, gfm: true, breaks: false }) as string;
  // Markers sit in text, never inside tags, after markdown links have already become <a>.
  const withChips = html.replace(/\[(\d{1,3})\](?![(\w])/g, (_m, n) => `<button type="button" class="cite" data-cite="${n}">${n}</button>`);
  const clean = DOMPurify.sanitize(withChips, { ADD_ATTR: ["data-cite"] });
  // Links in answers open in a new tab so the answer stays on screen.
  return clean.replace(/<a href=/g, '<a target="_blank" rel="noopener noreferrer" href=');
}
