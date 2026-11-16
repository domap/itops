// bootMsal / getToken / redirect against a stubbed @azure/msal-browser (no network, no DOM).
import { beforeEach, describe, expect, it, vi } from "vitest";

const stub = vi.hoisted(() => {
  class AuthError extends Error {
    constructor(
      public errorCode: string,
      public errorMessage = "",
      public subError = "",
    ) {
      super(errorCode);
    }
  }
  class BrowserAuthError extends AuthError {}
  class InteractionRequiredAuthError extends AuthError {}
  const account = { homeAccountId: "h", username: "jane@corp.com", name: "Jane Doe" };
  const pca = {
    accounts: [] as (typeof account)[],
    active: null as typeof account | null,
    handleRedirectPromise: vi.fn(async (): Promise<unknown> => null),
    acquireTokenSilent: vi.fn(async (): Promise<unknown> => ({ accessToken: "token" })),
    acquireTokenRedirect: vi.fn(async (): Promise<void> => {}),
  };
  class PublicClientApplication {
    initialize = vi.fn(async () => {});
    addEventCallback = vi.fn();
    handleRedirectPromise = () => pca.handleRedirectPromise();
    acquireTokenSilent = () => pca.acquireTokenSilent();
    acquireTokenRedirect = () => pca.acquireTokenRedirect();
    logoutRedirect = vi.fn(async () => {});
    getAllAccounts = () => pca.accounts;
    getActiveAccount = () => pca.active;
    setActiveAccount = (a: typeof account | null) => {
      pca.active = a;
    };
  }
  return { AuthError, BrowserAuthError, InteractionRequiredAuthError, PublicClientApplication, pca, account };
});

vi.mock("@azure/msal-browser", () => ({
  AuthError: stub.AuthError,
  BrowserAuthError: stub.BrowserAuthError,
  InteractionRequiredAuthError: stub.InteractionRequiredAuthError,
  PublicClientApplication: stub.PublicClientApplication,
  BrowserCacheLocation: { SessionStorage: "sessionStorage" },
  EventType: { LOGIN_SUCCESS: "msal:loginSuccess", ACQUIRE_TOKEN_SUCCESS: "msal:acquireTokenSuccess" },
}));

import type { AppConfig } from "../config";
import { bootMsal } from "./msal";
import { AuthInterrupted, getAuthDetail, getAuthProvider, getAuthStatus, LOGIN_PENDING_FLAG, setAuthStatus } from "./session";

const config: AppConfig = {
  authEnabled: true,
  tenantId: "tenant",
  spaClientId: "spa",
  apiScope: "api://api/access_as_user",
  sourceHosts: [],
};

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

beforeEach(() => {
  vi.stubGlobal("sessionStorage", memoryStorage());
  vi.stubGlobal("localStorage", memoryStorage());
  vi.stubGlobal("window", { location: { origin: "https://itops.example" } });
  setAuthStatus("ready");
  stub.pca.accounts = [];
  stub.pca.active = null;
  stub.pca.handleRedirectPromise.mockReset().mockResolvedValue(null);
  stub.pca.acquireTokenSilent.mockReset().mockResolvedValue({ accessToken: "token" });
  stub.pca.acquireTokenRedirect.mockReset().mockResolvedValue(undefined);
});

async function signedIn() {
  stub.pca.accounts = [stub.account];
  await bootMsal(config);
  return getAuthProvider()!;
}

describe("bootMsal", () => {
  it("sets Sign-in failed when a login was pending but no account came back (no loop)", async () => {
    sessionStorage.setItem(LOGIN_PENDING_FLAG, "1");
    await bootMsal(config);
    expect(getAuthStatus()).toBe("failed");
    expect(sessionStorage.getItem(LOGIN_PENDING_FLAG)).toBeNull();
  });

  it("stays ready and picks the account after a normal redirect", async () => {
    sessionStorage.setItem(LOGIN_PENDING_FLAG, "1");
    stub.pca.handleRedirectPromise.mockResolvedValue({ account: stub.account });
    await bootMsal(config);
    expect(getAuthStatus()).toBe("ready");
    expect(getAuthProvider()!.userName()).toBe("Jane Doe");
  });
});

describe("getToken", () => {
  it("maps AADSTS50105 to No access", async () => {
    const provider = await signedIn();
    stub.pca.acquireTokenSilent.mockRejectedValue(
      new stub.AuthError("invalid_grant", "AADSTS50105: The signed in user is not assigned to a role"),
    );
    await expect(provider.getToken()).rejects.toBeInstanceOf(AuthInterrupted);
    expect(getAuthStatus()).toBe("no-access");
    expect(stub.pca.acquireTokenRedirect).not.toHaveBeenCalled();
  });

  it.each([
    ["InteractionRequiredAuthError", () => new stub.InteractionRequiredAuthError("login_required")],
    ["BrowserAuthError timed_out", () => new stub.BrowserAuthError("timed_out")],
    ["BrowserAuthError monitor_window_timeout", () => new stub.BrowserAuthError("monitor_window_timeout")],
  ])("redirects on %s", async (_name, makeError) => {
    const provider = await signedIn();
    stub.pca.acquireTokenSilent.mockRejectedValue(makeError());
    await expect(provider.getToken()).rejects.toBeInstanceOf(AuthInterrupted);
    expect(stub.pca.acquireTokenRedirect).toHaveBeenCalledTimes(1);
    expect(getAuthStatus()).toBe("ready");
  });

  it("returns the token on success", async () => {
    const provider = await signedIn();
    await expect(provider.getToken()).resolves.toBe("token");
  });
});

describe("redirect", () => {
  it("ignores interaction_in_progress", async () => {
    const provider = await signedIn();
    stub.pca.acquireTokenRedirect.mockRejectedValue(new stub.BrowserAuthError("interaction_in_progress"));
    await provider.redirectToSignIn();
    expect(getAuthStatus()).toBe("ready");
  });

  it("shows Sign-in failed for any other redirect error", async () => {
    const provider = await signedIn();
    stub.pca.acquireTokenRedirect.mockRejectedValue(new stub.BrowserAuthError("redirect_in_iframe"));
    await provider.redirectToSignIn();
    expect(getAuthStatus()).toBe("failed");
    expect(getAuthDetail()).toBe("redirect_in_iframe");
  });
});
