// Spec (agent-driven clarification): option buttons render in the "needs more detail" box and a click re-asks
// "original question + option" (App sends it straight away as a clarification reply, see askRequest.ts). Node environment, no DOM: render to markup, and call the hook-free Clarify
// component directly to reach the buttons' click handlers.
import { isValidElement, type ReactElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { AgentAnswer } from "../types";
import { Clarify, followUpText } from "./AnswerCard";

function answer(over: Partial<AgentAnswer> = {}): AgentAnswer {
  return {
    request_id: "r1",
    status: "needs_clarification",
    question: "what happened with the payment issue last week?",
    answer_markdown: "",
    citations: [],
    sources: [],
    confidence: "none",
    clarification_question: "Do you mean INC-10234 or PRB-512?",
    clarification_options: ["INC-10234 checkout 502 errors", "PRB-512 pgbouncer pool exhaustion"],
    warnings: [],
    trace: [],
    usage: {},
    latency_ms: {},
    ...over,
  };
}

type ButtonProps = { onClick: () => void; children: ReactNode };

function buttons(node: ReactNode): ReactElement<ButtonProps>[] {
  if (Array.isArray(node)) return node.flatMap(buttons);
  if (!isValidElement<{ children?: ReactNode }>(node)) return [];
  const own = node.type === "button" ? [node as ReactElement<ButtonProps>] : [];
  return [...own, ...buttons(node.props.children)];
}

describe("Clarify", () => {
  it("renders the question, one button per option and the free-text button", () => {
    const html = renderToStaticMarkup(<Clarify answer={answer()} onFollowUp={() => {}} />);
    expect(html).toContain("Do you mean INC-10234 or PRB-512?");
    expect(html).toContain("INC-10234 checkout 502 errors");
    expect(html).toContain("PRB-512 pgbouncer pool exhaustion");
    expect(html).toContain("Add details to my question");
    expect(html.match(/<button/g)).toHaveLength(3);
    expect(html).toContain('role="group" aria-label="Suggested answers"');
  });

  it("clicking an option re-asks the original question plus the option", () => {
    const onFollowUp = vi.fn();
    const [first, , addDetails] = buttons(Clarify({ answer: answer(), onFollowUp }));
    first.props.onClick();
    expect(onFollowUp).toHaveBeenLastCalledWith(
      "what happened with the payment issue last week?\n\nINC-10234 checkout 502 errors",
    );
    addDetails.props.onClick();
    expect(onFollowUp).toHaveBeenLastCalledWith(followUpText("what happened with the payment issue last week?"));
    expect(onFollowUp).toHaveBeenLastCalledWith("what happened with the payment issue last week?\n\n");
  });

  it("with onAsk, an option is asked straight away and Add details still only pre-fills", () => {
    const onFollowUp = vi.fn();
    const onAsk = vi.fn();
    const [, second, addDetails] = buttons(Clarify({ answer: answer(), onFollowUp, onAsk }));
    second.props.onClick();
    expect(onAsk).toHaveBeenCalledWith("what happened with the payment issue last week?\n\nPRB-512 pgbouncer pool exhaustion");
    expect(onFollowUp).not.toHaveBeenCalled();
    addDetails.props.onClick();
    expect(onFollowUp).toHaveBeenCalledWith("what happened with the payment issue last week?\n\n");
    expect(onAsk).toHaveBeenCalledTimes(1);
  });

  it("shows only the free-text button without options, and nothing for other statuses", () => {
    const noOptions = renderToStaticMarkup(
      <Clarify answer={answer({ clarification_options: undefined })} onFollowUp={() => {}} />,
    );
    expect(noOptions.match(/<button/g)).toHaveLength(1);
    expect(renderToStaticMarkup(<Clarify answer={answer({ status: "answered" })} onFollowUp={() => {}} />)).toBe("");
  });
});
