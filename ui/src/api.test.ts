// Spec I/O matrix rows: "UI auth off", "UI 401 twice", "UI 403". Node environment: fetch, sessionStorage and the
// auth provider are stubbed; no DOM needed.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const msalLoaded = vi.fn();
vi.mock("@azure/msal-browser", () => {
  msalLoaded();
  return {};
});

import { ask, sendFeedback } from "./api";
import {
  AuthInterrupted,
  getAuthDetail,
  setAuthProvider,
  setAuthStatus,
  useAuthStatus,
  type AuthProvider,
} from "./auth/session";

// useAuthStatus is a hook; read the current status through a fake React store call instead.
vi.mock("react", () => ({
  useSyncExternalStore: (_subscribe: unknown, get: () => string) => get(),
}));

function memoryStorage(): Storage {
  const data = new Map<string, string>();
  return {
    get length() {
      return data.size;
    },
    clear: () => data.clear(),
    getItem: (k) => data.get(k) ?? null,
    key: (i) => [...data.keys()][i] ?? null,
    removeItem: (k) => void data.delete(k),
    setItem: (k, v) => void data.set(k, String(v)),
  };
}

const okBody = { request_id: "r1", status: "answered", question: "q", answer_markdown: "ok" };

function response(status: number, body: unknown = okBody): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function fakeProvider() {
  const provider = {
    getToken: vi.fn(async (forceRefresh?: boolean) => (forceRefresh ? "fresh-token" : "token")),
    redirectToSignIn: vi.fn(async () => {}),
    signOut: vi.fn(async () => {}),
    userName: () => "Jane Doe",
  } satisfies AuthProvider;
  return provider;
}

let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  vi.stubGlobal("sessionStorage", memoryStorage());
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  setAuthProvider(null);
  setAuthStatus("ready");
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function sentHeaders(call: number): Headers {
  return new Headers((fetchMock.mock.calls[call][1] as RequestInit).headers);
}

describe("UI auth off", () => {
  it("sends no Authorization header and never loads MSAL", async () => {
    fetchMock.mockResolvedValue(response(200));
    const answer = await ask("checkout 502");
    expect(answer.status).toBe("answered");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(sentHeaders(0).has("Authorization")).toBe(false);
    expect(sentHeaders(0).has("X-User-Id")).toBe(false);
    expect(msalLoaded).not.toHaveBeenCalled();
  });
});

describe("UI 401 twice", () => {
  it("retries once with forceRefresh, redirects once per tab, then shows Sign-in failed", async () => {
    const provider = fakeProvider();
    setAuthProvider(provider);
    fetchMock.mockImplementation(async () => response(401, { error: { code: "unauthenticated", message: "no" } }));

    // First sequence: token, forced refresh, then one redirect.
    await expect(ask("q")).rejects.toBeInstanceOf(AuthInterrupted);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(provider.getToken.mock.calls).toEqual([[false], [true]]);
    expect(sentHeaders(0).get("Authorization")).toBe("Bearer token");
    expect(sentHeaders(1).get("Authorization")).toBe("Bearer fresh-token");
    expect(provider.redirectToSignIn).toHaveBeenCalledTimes(1);
    expect(useAuthStatus()).toBe("ready");

    // Same tab session, flag already set: no further redirect, Sign-in failed instead (no loop).
    await expect(ask("q")).rejects.toBeInstanceOf(AuthInterrupted);
    expect(provider.getToken.mock.calls.filter(([force]) => force === true)).toHaveLength(2);
    expect(provider.redirectToSignIn).toHaveBeenCalledTimes(1);
    expect(useAuthStatus()).toBe("failed");
  });
});

describe("UI 403", () => {
  it("shows No access without a redirect or a token retry", async () => {
    const provider = fakeProvider();
    setAuthProvider(provider);
    fetchMock.mockResolvedValue(response(403, { error: { code: "forbidden", message: "no role" } }));

    await expect(ask("q")).rejects.toBeInstanceOf(AuthInterrupted);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(provider.getToken.mock.calls).toEqual([[false]]);
    expect(provider.redirectToSignIn).not.toHaveBeenCalled();
    expect(useAuthStatus()).toBe("no-access");
    expect(getAuthDetail()).toBe("no role");
  });
});

describe("ask request body", () => {
  function sentBody(call: number): unknown {
    return JSON.parse((fetchMock.mock.calls[call][1] as RequestInit).body as string);
  }

  it("sends clarification_reply false by default and true for a clarification reply", async () => {
    fetchMock.mockImplementation(async () => response(200));
    await ask("checkout 502");
    expect(sentBody(0)).toEqual({ question: "checkout 502", clarification_reply: false });
    await ask("checkout 502\n\nProduction", undefined, { clarificationReply: true });
    expect(sentBody(1)).toEqual({ question: "checkout 502\n\nProduction", clarification_reply: true });
  });
});

describe("sendFeedback", () => {
  it("sends a bearer token when sign-in is on", async () => {
    setAuthProvider(fakeProvider());
    fetchMock.mockResolvedValue(response(202, { status: "accepted" }));
    await sendFeedback("r1", "up");
    expect(sentHeaders(0).get("Authorization")).toBe("Bearer token");
  });

  it("sends no Authorization header when sign-in is off", async () => {
    fetchMock.mockResolvedValue(response(202, { status: "accepted" }));
    await sendFeedback("r1", "down", "wrong runbook");
    expect(sentHeaders(0).has("Authorization")).toBe(false);
  });
});
