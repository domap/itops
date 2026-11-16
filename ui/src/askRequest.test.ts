import { describe, expect, it } from "vitest";
import { clearReply, isReply, replyAfterAsk, resolveAsk, startReply } from "./askRequest";

const Q = "show me the incidents related to CMDB";

describe("resolveAsk", () => {
  it("an option click asks its text straight away as a reply", () => {
    expect(resolveAsk(`${Q}\n\nCMDB discovery`, "draft in the box", null)).toEqual({
      question: `${Q}\n\nCMDB discovery`,
      clarificationReply: true,
    });
  });

  it("the composer button (a click event) asks the composer text, not a reply without reply state", () => {
    expect(resolveAsk({ type: "click" }, "  checkout 502  ", null)).toEqual({ question: "checkout 502", clarificationReply: false });
  });

  it("nothing to ask returns null", () => {
    expect(resolveAsk(undefined, "   ", startReply(Q))).toBeNull();
    expect(resolveAsk("  ", "box", null)).toBeNull();
  });
});

describe("reply state", () => {
  it("Add details → the extended question is a reply", () => {
    const replyTo = startReply(Q);
    expect(resolveAsk(undefined, `${Q}\n\nproduction only`, replyTo)?.clarificationReply).toBe(true);
  });

  it("edited to unrelated text → not a reply", () => {
    const replyTo = startReply(Q);
    expect(resolveAsk(undefined, "how do I restart pgbouncer", replyTo)?.clarificationReply).toBe(false);
    expect(isReply("CMDB", replyTo)).toBe(false);
  });

  it("option click sets reply state, so a resend of the same text stays a reply", () => {
    const replyTo = startReply(Q);
    expect(replyTo).toBe(Q);
    expect(resolveAsk(undefined, `${Q}\n\nCMDB discovery`, replyTo)?.clarificationReply).toBe(true);
  });

  it("success, New question and history select clear it; an error keeps it", () => {
    const replyTo = startReply(Q);
    expect(replyAfterAsk(replyTo, true)).toBeNull();
    expect(clearReply()).toBeNull();
    const kept = replyAfterAsk(replyTo, false);
    expect(kept).toBe(Q);
    expect(resolveAsk(undefined, `${Q}\n\nCMDB discovery`, kept)?.clarificationReply).toBe(true);
    expect(resolveAsk(undefined, `${Q}\n\nCMDB discovery`, clearReply())?.clarificationReply).toBe(false);
  });

  it("an empty original question starts no reply", () => {
    expect(startReply("  ")).toBeNull();
  });
});
