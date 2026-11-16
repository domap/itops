"""Run the golden set against the configured environment and report quality metrics.

    uv run python eval/run_eval.py [--golden eval/golden_set.yaml] [--out eval/results.json]

Metrics
- source_recall      share of expected sources present in the evidence shown to the engineer
- mrr                reciprocal rank of the first expected source
- status_accuracy    answered / insufficient_evidence / needs_clarification as expected
- citation_coverage  mean grounding coverage over answered questions
- unknown_id_rate    answers that mentioned a ticket id not in evidence (target: 0)
"""

from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path

import yaml

from itops_agent.container import build_orchestrator
from itops_agent.models import AgentAnswer, UserContext


def _labels(ans: AgentAnswer) -> list[str]:
    return [f"{h.doc.record_id or ''} {h.doc.title}".lower() for h in ans.sources]


def _rank(labels: list[str], expected: list[str]) -> int | None:
    for i, label in enumerate(labels, start=1):
        if any(e.lower() in label for e in expected):
            return i
    return None


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--golden", type=Path, default=Path(__file__).with_name("golden_set.yaml"))
    p.add_argument("--out", type=Path, default=Path(__file__).with_name("results.json"))
    args = p.parse_args()

    cases = yaml.safe_load(args.golden.read_text())
    orch = build_orchestrator()
    rows = []
    for case in cases:
        user = UserContext(user_id="eval")
        ans = orch.ask(case["question"], user, request_id=f"eval-{case['id']}")
        labels = _labels(ans)
        expected = case.get("expected_sources", [])
        found = [e for e in expected if any(e.lower() in lab for lab in labels)]
        rank = _rank(labels, expected) if expected else None
        rows.append({
            "id": case["id"],
            "status": ans.status.value,
            "status_ok": ans.status.value == case.get("expected_status", ans.status.value),
            "recall": len(found) / len(expected) if expected else None,
            "rr": (1 / rank) if rank else (0.0 if expected else None),
            "coverage": ans.grounding.citation_coverage if ans.grounding else None,
            "unknown_ids": ans.grounding.unknown_record_ids if ans.grounding else [],
            "confidence": ans.confidence,
            "latency_ms": sum(ans.latency_ms.values()),
            "tokens": ans.usage,
        })
        print(f"{case['id']:<24} {ans.status.value:<22} conf={ans.confidence:<6} recall={rows[-1]['recall']}")

    def mean(key: str) -> float | None:
        vals = [r[key] for r in rows if r[key] is not None]
        return round(statistics.mean(vals), 3) if vals else None

    summary = {
        "cases": len(rows),
        "source_recall": mean("recall"),
        "mrr": mean("rr"),
        "status_accuracy": round(sum(r["status_ok"] for r in rows) / len(rows), 3),
        "citation_coverage": mean("coverage"),
        "unknown_id_rate": round(sum(bool(r["unknown_ids"]) for r in rows) / len(rows), 3),
        "p95_latency_ms": sorted(r["latency_ms"] for r in rows)[max(0, int(len(rows) * 0.95) - 1)],
    }
    args.out.write_text(json.dumps({"summary": summary, "rows": rows}, indent=2))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
