"""Command line: `itops-ask "why is checkout returning 502s?"`."""

from __future__ import annotations

import argparse
import json

from itops_agent.config import get_settings
from itops_agent.container import build_orchestrator
from itops_agent.models import UserContext
from itops_agent.observability.logging import configure_logging


def main() -> None:
    parser = argparse.ArgumentParser(description="Ask the IT Ops assistant a question.")
    parser.add_argument("question")
    parser.add_argument("--user", default="cli-user")
    parser.add_argument("--json", action="store_true", help="Print the full JSON response")
    args = parser.parse_args()

    configure_logging("WARNING")
    orchestrator = build_orchestrator(get_settings())
    user = UserContext(user_id=args.user)
    answer = orchestrator.ask(args.question, user)
    if args.json:
        print(json.dumps(answer.model_dump(mode="json"), indent=2))
        return
    print(answer.answer_markdown)
    print(f"\n[status: {answer.status.value} | confidence: {answer.confidence}]")
    for w in answer.warnings:
        print(f"! {w}")


if __name__ == "__main__":
    main()
