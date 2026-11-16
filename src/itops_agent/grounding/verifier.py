"""Deterministic grounding checks on the Summary Agent's draft.

No LLM involved, so the check itself cannot hallucinate:
  1. Citation coverage - share of factual text (by characters) that carries a citation.
  2. Unknown records - every Ivanti reference in the answer (INC-10234, "incident 10234",
                      "#10234") must appear in the evidence.
  3. Truncation      - a draft cut off by max_tokens is never shown as complete.
"""

from __future__ import annotations

import re

from itops_agent.agents.summary_agent import DraftAnswer
from itops_agent.models import GroundingReport
from itops_agent.retrieval.ivanti import extract_refs

# Text that states structure or uncertainty rather than facts needs no citation.
EXEMPT_SECTION_RE = re.compile(r"^#+\s*(confidence|gaps|related records)", re.I | re.M)
NON_FACTUAL_RE = re.compile(
    r"(not (documented|found|available|covered)|no (matching|relevant)|couldn'?t find|could not find|"
    r"insufficient evidence|unclear|verify with|escalate|i (don'?t|do not) have)", re.I)
MIN_FACTUAL_CHARS = 25


def _factual(text: str) -> bool:
    stripped = re.sub(r"^[\s#>*\-\d.)]+", "", text.strip())
    if len(stripped) < MIN_FACTUAL_CHARS:
        return False
    return not NON_FACTUAL_RE.search(stripped)


def verify(draft: DraftAnswer, known_ids: set[str], min_coverage: float,
           known_numbers: set[str] | None = None) -> GroundingReport:
    reasons: list[str] = []
    cited_chars = total_chars = 0
    uncited: list[str] = []
    in_exempt_section = False

    for seg in draft.segments:
        # Track headings inside the segment so the "Confidence & gaps" section is exempt.
        heads = list(re.finditer(r"^#+\s*.*$", seg.text, re.M))
        if heads:
            in_exempt_section = bool(EXEMPT_SECTION_RE.match(heads[-1].group(0)))
            body = seg.text[heads[-1].end():]
        else:
            body = seg.text
        if in_exempt_section or not _factual(body):
            continue
        size = len(body.strip())
        total_chars += size
        if seg.citation_indexes:
            cited_chars += size
        else:
            uncited.append(body.strip()[:200])

    coverage = 1.0 if total_chars == 0 else cited_chars / total_chars
    if coverage < min_coverage:
        reasons.append(f"citation coverage {coverage:.0%} is below {min_coverage:.0%}")

    refs = extract_refs(draft.markdown)
    numbers = known_numbers if known_numbers is not None else {i.split("-", 1)[1] for i in known_ids}
    unknown = sorted(set(refs.ids) - known_ids) + sorted(f"#{n}" for n in set(refs.numbers) - numbers)
    if unknown:
        reasons.append(f"mentions Ivanti records not found in the evidence: {', '.join(unknown)}")

    if draft.stop_reason == "max_tokens":
        reasons.append("answer was truncated")
    if draft.stop_reason == "refusal":
        reasons.append("model declined to answer")
    if not draft.markdown.strip():
        reasons.append("empty answer")

    return GroundingReport(
        citation_coverage=round(coverage, 3),
        uncited_sentences=uncited[:10],
        unknown_record_ids=unknown,
        passed=not reasons,
        reasons=reasons,
    )
