// All network calls. The only place that attaches access tokens (AD-12).
import { AuthInterrupted, claimApiRedirect, getAuthProvider, setAuthStatus } from "./auth/session";
import type { AgentAnswer } from "./types";

const BASE = "/api";

export class ApiError extends Error {
  constructor(message: string, readonly status?: number, readonly code?: string) {
    super(message);
  }
}

export { AuthInterrupted };

/** Parses the API error envelope {"error":{code,message}} and the older FastAPI {"detail"} shape. */
async function readError(res: Response): Promise<ApiError> {
  let body: unknown;
  try {
    body = await res.json();
  } catch {
    // Non-JSON (e.g. an HTML/XML page from a proxy or CDN).
    return new ApiError("The assistant backend is unavailable. Try again shortly.", res.status, "upstream_unavailable");
  }
  const b = body as { error?: { code?: unknown; message?: unknown }; detail?: unknown } | null;
  if (b?.error && typeof b.error.message === "string") {
    return new ApiError(b.error.message, res.status, typeof b.error.code === "string" ? b.error.code : undefined);
  }
  if (typeof b?.detail === "string") return new ApiError(b.detail, res.status);
  if (Array.isArray(b?.detail)) {
    return new ApiError(b.detail.map((d: { msg?: string }) => d.msg).join("; "), res.status);
  }
  return new ApiError(res.statusText || `HTTP ${res.status}`, res.status);
}

async function send(path: string, init: RequestInit, forceRefresh: boolean): Promise<Response> {
  const headers = new Headers(init.headers);
  const provider = getAuthProvider();
  if (provider) {
    let token: string;
    try {
      token = await provider.getToken(forceRefresh);
    } catch (err) {
      if (err instanceof AuthInterrupted) throw err;
      throw new ApiError((err as Error).message || "Could not get a sign-in token.");
    }
    headers.set("Authorization", `Bearer ${token}`);
  }
  try {
    return await fetch(`${BASE}${path}`, { ...init, headers });
  } catch (err) {
    if ((err as Error).name === "AbortError") throw err;
    throw new ApiError("Could not reach the assistant backend. Is it running?");
  }
}

/**
 * Authenticated call. 401: retry once with a refreshed token, then redirect at most once per tab session,
 * then the Sign-in failed screen. 403: the No access screen (never a redirect).
 */
async function call(path: string, init: RequestInit): Promise<Response> {
  const provider = getAuthProvider();
  let res = await send(path, init, false);
  if (res.status === 401 && provider) {
    res = await send(path, init, true);
    if (res.status === 401) {
      if (claimApiRedirect()) {
        await provider.redirectToSignIn();
      } else {
        setAuthStatus("failed", "The assistant rejected your sign-in.");
      }
      throw new AuthInterrupted();
    }
  }
  if (res.status === 401 && !provider) {
    throw new ApiError("The API requires sign-in, but sign-in is off in config.json.", 401, "unauthenticated");
  }
  if (res.status === 403) {
    // The API says why (client, scope or role); the No access screen shows it under the group text.
    setAuthStatus("no-access", (await readError(res)).message);
    throw new AuthInterrupted();
  }
  if (!res.ok) throw await readError(res);
  return res;
}

export interface AskOptions {
  /** The question answers a clarification: the backend never asks again (one round, then "not found"). */
  clarificationReply?: boolean;
}

export async function ask(question: string, signal?: AbortSignal, opts: AskOptions = {}): Promise<AgentAnswer> {
  const res = await call("/v1/ask", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question, clarification_reply: opts.clarificationReply ?? false }),
    signal,
  });
  return (await res.json()) as AgentAnswer;
}

export async function sendFeedback(requestId: string, rating: "up" | "down", comment?: string): Promise<void> {
  await call("/v1/feedback", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ request_id: requestId, rating, comment: comment || null }),
  });
}

export async function health(): Promise<{ status: string; version?: string } | null> {
  try {
    const res = await fetch(`${BASE}/healthz`, { signal: AbortSignal.timeout(4000) });
    return res.ok ? await res.json() : null;
  } catch {
    return null;
  }
}
