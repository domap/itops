// Runtime config (AD-12), read from /config.json before anything renders. It is never part of the build:
// the hosting layer supplies it per environment, and in dev Vite serves ui/config.dev.json. IDs only, no secrets.

export interface AppConfig {
  authEnabled: boolean;
  tenantId: string;
  spaClientId: string;
  /** Full form: api://<apiAppId>/access_as_user */
  apiScope: string;
  sourceHosts: string[];
}

export class ConfigError extends Error {}

let current: AppConfig | null = null;

function isString(v: unknown): v is string {
  return typeof v === "string";
}

export function parseConfig(raw: unknown): AppConfig {
  if (!raw || typeof raw !== "object") throw new ConfigError("config.json is not a JSON object.");
  const c = raw as Record<string, unknown>;
  if (typeof c.authEnabled !== "boolean") throw new ConfigError("config.json: authEnabled must be true or false.");
  const sourceHosts = c.sourceHosts ?? [];
  if (!Array.isArray(sourceHosts) || !sourceHosts.every(isString)) {
    throw new ConfigError("config.json: sourceHosts must be a list of host names.");
  }
  const config: AppConfig = {
    authEnabled: c.authEnabled,
    tenantId: isString(c.tenantId) ? c.tenantId.trim() : "",
    spaClientId: isString(c.spaClientId) ? c.spaClientId.trim() : "",
    apiScope: isString(c.apiScope) ? c.apiScope.trim() : "",
    sourceHosts,
  };
  if (config.authEnabled) {
    if (!config.tenantId) throw new ConfigError("config.json: tenantId is required when authEnabled is true.");
    if (!config.spaClientId) throw new ConfigError("config.json: spaClientId is required when authEnabled is true.");
    if (!/^api:\/\/[^/]+\/access_as_user$/.test(config.apiScope)) {
      throw new ConfigError("config.json: apiScope must be the full form api://<apiAppId>/access_as_user.");
    }
  }
  return config;
}

export async function loadConfig(): Promise<AppConfig> {
  let res: Response;
  try {
    res = await fetch("/config.json", { cache: "no-store" });
  } catch {
    throw new ConfigError("Could not load /config.json.");
  }
  if (!res.ok) throw new ConfigError(`Could not load /config.json (HTTP ${res.status}).`);
  let raw: unknown;
  try {
    raw = await res.json();
  } catch {
    throw new ConfigError("/config.json is not valid JSON.");
  }
  current = parseConfig(raw);
  return current;
}

export function getConfig(): AppConfig {
  if (!current) throw new ConfigError("Config not loaded.");
  return current;
}
