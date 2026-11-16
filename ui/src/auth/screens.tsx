// Full-page auth screens (AD-12). MSAL-free, so the Configuration missing screen works without any auth code.
import type { ReactNode } from "react";
import { getAuthDetail, getAuthProvider, resetSignIn, signOutUser, useAuthStatus } from "./session";

const USERS_GROUP = "ITOps Users";

function Screen({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="auth-screen">
      <section className="card auth-screen__card" role="alert">
        <h2>{title}</h2>
        {children}
      </section>
    </div>
  );
}

export function ConfigMissingScreen({ message }: { message?: string }) {
  return (
    <Screen title="Configuration missing">
      <p>The IT Ops Assistant could not load its configuration (<code>/config.json</code>), so it cannot start.</p>
      {message && <p className="muted">{message}</p>}
      <p className="muted">Ask the team that runs the assistant to check the deployment.</p>
    </Screen>
  );
}

export function SigningInScreen() {
  return (
    <div className="auth-screen" aria-busy="true">
      <p className="muted">Signing you in with Microsoft…</p>
    </div>
  );
}

export function SignInFailedScreen() {
  const detail = getAuthDetail();
  return (
    <Screen title="Sign-in failed">
      <p>We couldn’t sign you in to the IT Ops Assistant.</p>
      {detail && <p className="muted">{detail}</p>}
      <button type="button" className="btn btn--primary" onClick={resetSignIn}>
        Try again
      </button>
    </Screen>
  );
}

export function NoAccessScreen() {
  const provider = getAuthProvider();
  const detail = getAuthDetail();
  return (
    <Screen title="No access">
      <p>
        Your account isn’t allowed to use the IT Ops Assistant. Access is granted through the <strong>{USERS_GROUP}</strong>{" "}
        group; ask your manager or the service desk to add you.
      </p>
      {detail && <p className="muted">{detail}</p>}
      {provider && (
        <button type="button" className="btn btn--soft" onClick={() => signOutUser(provider)}>
          Sign in with a different account
        </button>
      )}
    </Screen>
  );
}

/** Shows the Sign-in failed / No access screens when the auth status says so; otherwise the app. */
export function AuthGate({ children }: { children: ReactNode }) {
  const status = useAuthStatus();
  if (status === "no-access") return <NoAccessScreen />;
  if (status === "failed") return <SignInFailedScreen />;
  return <>{children}</>;
}
