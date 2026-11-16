// The one MSAL instance (AD-12). Loaded only when config.authEnabled is true (dynamic import from main.tsx).
import {
  AuthError,
  BrowserAuthError,
  BrowserCacheLocation,
  EventType,
  InteractionRequiredAuthError,
  PublicClientApplication,
  type AccountInfo,
  type AuthenticationResult,
  type EventMessage,
} from "@azure/msal-browser";
import type { AppConfig } from "../config";
import { AuthInterrupted, isLoginPending, setAuthProvider, setAuthStatus, setLoginPending } from "./session";

const SILENT_TIMEOUT_CODES = new Set(["timed_out", "monitor_window_timeout"]);
const NO_ACCESS_CODE = "AADSTS50105";

/** Silent token failure that needs an interactive redirect. */
export function needsInteraction(err: unknown): boolean {
  if (err instanceof InteractionRequiredAuthError) return true;
  return err instanceof BrowserAuthError && SILENT_TIMEOUT_CODES.has(err.errorCode);
}

/** Entra AADSTS50105: the user is not assigned to the app (not in the ITOps Users group). */
export function isNoAccess(err: unknown): boolean {
  if (!(err instanceof AuthError)) return false;
  return [err.errorCode, err.errorMessage, err.subError].some((s) => typeof s === "string" && s.includes(NO_ACCESS_CODE));
}

function bridgeUri(): string {
  return `${window.location.origin}/redirect.html`;
}

export interface MsalBoot {
  instance: PublicClientApplication;
}

/** Create, initialize and process any redirect response. Never throws: failures set the auth status. */
export async function bootMsal(config: AppConfig): Promise<MsalBoot> {
  const scopes = [config.apiScope];
  // Construction can throw (bad config); main.tsx catches it and shows the Sign-in failed screen.
  const instance = new PublicClientApplication({
    auth: {
      clientId: config.spaClientId,
      authority: `https://login.microsoftonline.com/${config.tenantId}`,
      redirectUri: bridgeUri(),
      postLogoutRedirectUri: bridgeUri(),
    },
    cache: { cacheLocation: BrowserCacheLocation.SessionStorage },
  });

  const account = (): AccountInfo | null => instance.getActiveAccount() ?? instance.getAllAccounts()[0] ?? null;

  const redirect = async (): Promise<void> => {
    try {
      await instance.acquireTokenRedirect({ scopes, account: account() ?? undefined });
    } catch (err) {
      // interaction_in_progress: another redirect is already under way. Anything else: show Sign-in failed.
      if (err instanceof BrowserAuthError && err.errorCode === "interaction_in_progress") return;
      setAuthStatus("failed", err instanceof AuthError ? err.errorCode : "Could not start sign-in.");
    }
  };

  setAuthProvider({
    async getToken(forceRefresh = false) {
      const acct = account();
      if (!acct) {
        await redirect();
        throw new AuthInterrupted();
      }
      try {
        const result = await instance.acquireTokenSilent({ scopes, account: acct, forceRefresh });
        return result.accessToken;
      } catch (err) {
        if (isNoAccess(err)) {
          setAuthStatus("no-access");
          throw new AuthInterrupted();
        }
        if (needsInteraction(err)) {
          await redirect();
          throw new AuthInterrupted();
        }
        throw new Error("Could not get a sign-in token. Try again.");
      }
    },
    redirectToSignIn: redirect,
    async signOut(clearAppState) {
      clearAppState();
      await instance.logoutRedirect({ account: account() ?? undefined, postLogoutRedirectUri: bridgeUri() });
    },
    userName() {
      const acct = account();
      return acct ? acct.name || acct.username || null : null;
    },
  });

  try {
    await instance.initialize();
    instance.addEventCallback((event: EventMessage) => {
      if (
        (event.eventType === EventType.LOGIN_SUCCESS || event.eventType === EventType.ACQUIRE_TOKEN_SUCCESS) &&
        event.payload &&
        "account" in event.payload &&
        event.payload.account
      ) {
        instance.setActiveAccount(event.payload.account as AccountInfo);
      }
    });
    const result: AuthenticationResult | null = await instance.handleRedirectPromise();
    const acct = result?.account ?? account();
    if (acct) {
      instance.setActiveAccount(acct);
      setLoginPending(false);
    } else if (isLoginPending()) {
      // We sent the user to sign in and came back without an account: stop instead of looping.
      setLoginPending(false);
      setAuthStatus("failed", "Sign-in did not complete.");
    }
  } catch (err) {
    setLoginPending(false);
    if (isNoAccess(err)) setAuthStatus("no-access");
    else setAuthStatus("failed", err instanceof AuthError ? err.errorCode : null);
  }
  return { instance };
}
