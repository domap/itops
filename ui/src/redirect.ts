// MSAL redirect bridge (AD-12): the redirectUri and postLogoutRedirectUri. It hands the auth response back to
// the main app (or the hidden iframe's parent) and never loads MsalProvider or the app bundle.
import { broadcastResponseToMainFrame } from "@azure/msal-browser/redirect-bridge";

broadcastResponseToMainFrame().catch(() => {
  // No auth payload (e.g. after sign-out) or a malformed response: go back to the app's top level.
  if (window.top === window) window.location.replace("/");
});
