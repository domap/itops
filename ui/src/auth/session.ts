// MSAL-free auth state shared by api.ts, App and the screens. The MSAL code (auth/msal.ts) is loaded with a
// dynamic import only when config.authEnabled is true, and registers itself here as the AuthProvider. With
// sign-in off, no provider exists, no MSAL code runs and no Authorization header is sent.
import { useSyncExternalStore } from "react";

export interface AuthProvider {
  /** Access token for the API scope (acquireTokenSilent, falling back to a redirect). */
  getToken(forceRefresh?: boolean): Promise<string>;
  /** Interactive token redirect for the API scope; the page navigates away. */
  redirectToSignIn(): Promise<void>;
  /** Clears app state, then logoutRedirect. */
  signOut(clearAppState: () => void): Promise<void>;
  userName(): string | null;
}

/** Thrown when a sign-in redirect started or an auth screen took over; callers should not show an error. */
export class AuthInterrupted extends Error {
  constructor(message = "Sign-in required.") {
    super(message);
    this.name = "AuthInterrupted";
  }
}

export type AuthStatus = "ready" | "failed" | "no-access";

let provider: AuthProvider | null = null;
let status: AuthStatus = "ready";
let detail: string | null = null;
const listeners = new Set<() => void>();

export function setAuthProvider(p: AuthProvider | null): void {
  provider = p;
}

export function getAuthProvider(): AuthProvider | null {
  return provider;
}

export function setAuthStatus(next: AuthStatus, message: string | null = null): void {
  status = next;
  detail = message;
  listeners.forEach((l) => l());
}

export function getAuthStatus(): AuthStatus {
  return status;
}

export function getAuthDetail(): string | null {
  return detail;
}

export function useAuthStatus(): AuthStatus {
  return useSyncExternalStore(
    (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    () => status,
  );
}

// --- sessionStorage flags (per tab) ------------------------------------------------------------

const API_REDIRECT_FLAG = "itops-auth-api-401-redirected";
export const LOGIN_PENDING_FLAG = "itops-auth-login-pending";

function readFlag(key: string): boolean {
  try {
    return sessionStorage.getItem(key) === "1";
  } catch {
    return true; // storage blocked: behave as if already used, so we never loop
  }
}

function writeFlag(key: string, on: boolean): void {
  try {
    if (on) sessionStorage.setItem(key, "1");
    else sessionStorage.removeItem(key);
  } catch {
    // ignore
  }
}

/** API 401 after a forced refresh: allow one redirect per tab session. Returns false once used. */
export function claimApiRedirect(): boolean {
  if (readFlag(API_REDIRECT_FLAG)) return false;
  writeFlag(API_REDIRECT_FLAG, true);
  return true;
}

export function isLoginPending(): boolean {
  try {
    return sessionStorage.getItem(LOGIN_PENDING_FLAG) === "1";
  } catch {
    return false;
  }
}

export function setLoginPending(on: boolean): void {
  writeFlag(LOGIN_PENDING_FLAG, on);
}

/** App question history (localStorage). Cleared on sign-out. */
export const HISTORY_KEY = "itops-ui-history";

/** Everything the app keeps for a signed-in user: history plus the per-tab sign-in loop guards. */
export function clearAppState(): void {
  try {
    localStorage.removeItem(HISTORY_KEY);
  } catch {
    // ignore
  }
  writeFlag(API_REDIRECT_FLAG, false);
  writeFlag(LOGIN_PENDING_FLAG, false);
}

/** Sign out (both the header button and the No access screen). */
export function signOutUser(provider: AuthProvider): void {
  provider.signOut(clearAppState).catch(() => setAuthStatus("failed", "Sign-out failed."));
}

/** "Try again" on the Sign-in failed screen: reset the loop guards and start over. */
export function resetSignIn(): void {
  writeFlag(API_REDIRECT_FLAG, false);
  writeFlag(LOGIN_PENDING_FLAG, false);
  window.location.assign("/");
}
