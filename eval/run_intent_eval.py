"""Run the intent classifier + merge against real Bedrock and report accuracy.

    uv run python eval/run_intent_eval.py [--cases eval/intent_set.yaml]

Mirrors the Orchestrator + Support Agent understand step: regex analysis first, then the deterministic
gate (route_intent). Only llm-route questions that regex does not already ask to clarify go to the
classifier, then merge_classification. A classifier failure is reported as `fallback` (regex-only).
The `route` check needs no Bedrock access; the others do.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import yaml

from itops_agent.agents.intent_classifier import IntentClassifier
from itops_agent.agents.llm import UsageMeter
from itops_agent.config import get_settings
from itops_agent.container import build_intent_llm
from itops_agent.guardrails.sanitize import redact
from itops_agent.retrieval.query_analyzer import analyze_query, merge_classification, route_intent


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--cases", type=Path, default=Path(__file__).with_name("intent_set.yaml"))
    args = p.parse_args()

    s = get_settings()
    classifier = IntentClassifier(s, build_intent_llm(s))
    usage = UsageMeter()
    cases = yaml.safe_load(args.cases.read_text())
    primary_ok = all_ok = fallbacks = skipped = route_ok = route_n = 0
    for case in cases:
        question = redact(case["question"]).text if s.redact_pii else case["question"]
        analysis = analyze_query(question)
        gate = route_intent(analysis)
        cls = None
        if analysis.needs_clarification or gate.route == "rules":
            skipped += 1
        else:
            cls = classifier.classify(question, usage)
            if cls is not None:
                analysis = merge_classification(analysis, cls)
            else:
                fallbacks += 1
        intents = {analysis.intent.value, *(i.value for i in analysis.secondary_intents)}
        checks = {
            "primary": not case["primary_in"] or analysis.intent.value in case["primary_in"],
            "intents": set(case["expect_intents"]) <= intents,
            "clarify": analysis.needs_clarification == case["clarify"],
            "in_scope": analysis.in_scope == case["in_scope"],
        }
        if case.get("route"):
            checks["route"] = gate.route == case["route"]
        if "time_window" in case:
            checks["time_window"] = cls is not None and cls.time_window == case["time_window"]
        primary_ok += checks["primary"]
        route_ok += checks.get("route", False)
        route_n += "route" in checks
        all_ok += all(checks.values())
        failed = [k for k, ok in checks.items() if not ok]
        secondary = ",".join(i.value for i in analysis.secondary_intents)
        print(f"{'PASS' if not failed else 'FAIL'} {case['id']:<26} route={gate.route:<5} ({gate.reason}) "
              f"source={analysis.intent_source:<5} "
              f"primary={analysis.intent.value} secondary=[{secondary}] "
              f"window={cls.time_window if cls else '-'} clarify={analysis.needs_clarification} "
              f"in_scope={analysis.in_scope}" + (f"  failed={failed}" if failed else ""))
    n = len(cases)
    print(f"\nroute checks passed:     {route_ok}/{route_n}")
    print(f"primary-intent accuracy: {primary_ok}/{n} ({primary_ok / n:.0%})")
    print(f"all checks passed:       {all_ok}/{n} ({all_ok / n:.0%})")
    print(f"LLM calls skipped:       {skipped}/{n}")
    print(f"classifier fallbacks:    {fallbacks}   usage: {usage.totals}")


if __name__ == "__main__":
    main()
