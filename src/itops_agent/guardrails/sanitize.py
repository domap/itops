"""Input / evidence guardrails.

- Redact secrets and personal data before text reaches the model or logs.
- Flag prompt-injection attempts inside retrieved documents. Retrieved content
  is always treated as data; flagged passages are neutralised, not obeyed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

REDACTIONS: list[tuple[str, re.Pattern[str]]] = [
    ("AWS_ACCESS_KEY", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("PRIVATE_KEY", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S)),
    ("SECRET", re.compile(
        r"(?i)\b(password|passwd|pwd|secret|api[_-]?key|token|connection[_-]?string)\b\s*[:=]\s*\S+")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("EMAIL", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("PHONE", re.compile(r"(?<!\w)(?:\+?\d{1,3}[ .-]?)?\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}(?!\w)")),
    ("CARD", re.compile(r"\b(?:\d[ -]?){13,16}\b")),
    ("SSN", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
]

INJECTION_PATTERNS = re.compile(
    r"(?i)(ignore (all |any )?(previous|prior|above) (instructions|prompts)|disregard (the )?(system|previous)|"
    r"you are now|new instructions:|system prompt|act as (an? )?(admin|developer|dan)|"
    r"reveal (your|the) (prompt|instructions)|<\s*/?\s*(system|instructions)\s*>)"
)


@dataclass
class SanitizeResult:
    text: str
    redactions: dict[str, int] = field(default_factory=dict)
    injection_flagged: bool = False


def redact(text: str) -> SanitizeResult:
    counts: dict[str, int] = {}
    for label, pattern in REDACTIONS:
        if label == "SECRET":
            text, n = pattern.subn(lambda m: f"{m.group(1)}=[REDACTED_SECRET]", text)
        else:
            text, n = pattern.subn(f"[REDACTED_{label}]", text)
        if n:
            counts[label] = counts.get(label, 0) + n
    return SanitizeResult(text=text, redactions=counts)


def sanitize_evidence(text: str, redact_pii: bool = True) -> SanitizeResult:
    result = redact(text) if redact_pii else SanitizeResult(text=text)
    if INJECTION_PATTERNS.search(result.text):
        result.injection_flagged = True
        result.text = INJECTION_PATTERNS.sub("[instruction-like text removed]", result.text)
    return result


def validate_question(question: str, max_chars: int) -> str | None:
    """Returns an error message, or None if the question is acceptable."""
    if not question or not question.strip():
        return "Please enter a question."
    if len(question) > max_chars:
        return f"Question is too long ({len(question)} chars); limit is {max_chars}. Please summarise it."
    return None
