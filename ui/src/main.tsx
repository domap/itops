import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import { AuthGate, ConfigMissingScreen } from "./auth/screens";
import { setAuthStatus } from "./auth/session";
import { ConfigError, loadConfig } from "./config";
import "./styles.css";

const root = createRoot(document.getElementById("root")!);

async function main(): Promise<void> {
  let config;
  try {
    config = await loadConfig();
  } catch (err) {
    root.render(<ConfigMissingScreen message={err instanceof ConfigError ? err.message : undefined} />);
    return;
  }

  if (!config.authEnabled) {
    // Sign-in off: no MSAL code is loaded or run, and api.ts sends no Authorization header.
    root.render(
      <StrictMode>
        <AuthGate>
          <App />
        </AuthGate>
      </StrictMode>,
    );
    return;
  }

  // MSAL is loaded only now, in its own chunk.
  try {
    const [{ bootMsal }, { MsalRoot }] = await Promise.all([import("./auth/msal"), import("./auth/MsalRoot")]);
    const { instance } = await bootMsal(config);
    root.render(
      <StrictMode>
        <AuthGate>
          <MsalRoot instance={instance} apiScope={config.apiScope}>
            <App />
          </MsalRoot>
        </AuthGate>
      </StrictMode>,
    );
  } catch {
    // Chunk failed to load or MSAL could not be created: show Sign-in failed instead of a blank page.
    setAuthStatus("failed", "The sign-in component could not be loaded.");
    root.render(
      <StrictMode>
        <AuthGate>{null}</AuthGate>
      </StrictMode>,
    );
  }
}

void main();
