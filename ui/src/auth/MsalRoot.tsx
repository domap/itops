// MsalProvider + the sign-in trigger. Loaded only when config.authEnabled is true (dynamic import).
import { InteractionStatus, type PublicClientApplication } from "@azure/msal-browser";
import { MsalProvider, useMsal } from "@azure/msal-react";
import { useEffect, type ReactNode } from "react";
import { SigningInScreen } from "./screens";
import { setAuthStatus, setLoginPending } from "./session";

// One sign-in redirect per page load (StrictMode runs effects twice; a second call would fail with
// interaction_in_progress).
let loginStarted = false;

function RequireAccount({ apiScope, children }: { apiScope: string; children: ReactNode }) {
  const { instance, inProgress, accounts } = useMsal();
  const signedIn = accounts.length > 0;

  useEffect(() => {
    if (signedIn || inProgress !== InteractionStatus.None || loginStarted) return;
    loginStarted = true;
    setLoginPending(true);
    instance.loginRedirect({ scopes: [apiScope], redirectUri: `${window.location.origin}/redirect.html` }).catch(() => {
      setLoginPending(false);
      setAuthStatus("failed", "Could not start sign-in.");
    });
  }, [signedIn, inProgress, instance, apiScope]);

  return signedIn ? <>{children}</> : <SigningInScreen />;
}

export function MsalRoot({
  instance,
  apiScope,
  children,
}: {
  instance: PublicClientApplication;
  apiScope: string;
  children: ReactNode;
}) {
  return (
    <MsalProvider instance={instance}>
      <RequireAccount apiScope={apiScope}>{children}</RequireAccount>
    </MsalProvider>
  );
}
