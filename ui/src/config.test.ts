import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { ConfigError, parseConfig } from "./config";

const valid = {
  authEnabled: true,
  tenantId: "11111111-1111-1111-1111-111111111111",
  spaClientId: "33333333-3333-3333-3333-333333333333",
  apiScope: "api://22222222-2222-2222-2222-222222222222/access_as_user",
  sourceHosts: ["corp.atlassian.net"],
};

describe("parseConfig", () => {
  it("accepts a complete auth-enabled config", () => {
    expect(parseConfig(valid)).toEqual(valid);
  });

  it.each([
    ["non-boolean authEnabled", { ...valid, authEnabled: "true" }],
    ["missing tenantId", { ...valid, tenantId: undefined }],
    ["blank spaClientId", { ...valid, spaClientId: "  " }],
    ["short apiScope", { ...valid, apiScope: "access_as_user" }],
    ["apiScope without api://", { ...valid, apiScope: "22222222/access_as_user" }],
    ["apiScope with another scope", { ...valid, apiScope: "api://2222/other" }],
    ["sourceHosts not a string list", { ...valid, sourceHosts: [1] }],
    ["not an object", null],
  ])("rejects %s", (_name, raw) => {
    expect(() => parseConfig(raw)).toThrow(ConfigError);
  });

  it("parses ui/config.dev.json with sign-in off", () => {
    const raw: unknown = JSON.parse(readFileSync(new URL("../config.dev.json", import.meta.url), "utf-8"));
    expect(parseConfig(raw).authEnabled).toBe(false);
  });

  it("parses ui/config.example.json with sign-in on", () => {
    const raw: unknown = JSON.parse(readFileSync(new URL("../config.example.json", import.meta.url), "utf-8"));
    expect(parseConfig(raw).authEnabled).toBe(true);
  });
});
