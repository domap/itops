"""Intent classifier: one small structured-output call after the regex analyzer (AD-21).

Not a Persona: a pipeline step with a frozen system prompt, no tools and JSON-schema output. Any
failure returns None so the Support Agent falls back to regex-only analysis; the request never fails
because of the classifier.
"""

from __future__ import annotations

import re
from typing import Any, get_args

from itops_agent.agents.llm import LLM, UsageMeter
from itops_agent.agents.personas import INTENT_CLASSIFIER_SYSTEM, SUPPORT_AGENT
from itops_agent.config import Settings
from itops_agent.models import Intent, IntentClassification, TimeWindow
from itops_agent.observability.logging import get_logger

log = get_logger(__name__)

# Support Agent skill names the classifier may suggest (handoff is not a search skill).
_CLOSE_TAG = re.compile(r"</question", re.I)

INTENT_SKILLS: tuple[str, ...] = tuple(s.name for s in SUPPORT_AGENT.skills if s.name != "handoff")


def _nullable_string() -> dict[str, Any]:
    return {"anyOf": [{"type": "string"}, {"type": "null"}]}


def classification_schema() -> dict[str, Any]:
    intents = [i.value for i in Intent]
    props: dict[str, Any] = {
        "primary_intent": {"type": "string", "enum": intents},
        "secondary_intents": {"type": "array", "items": {"type": "string", "enum": intents}},
        "service": _nullable_string(),
        "symptom": _nullable_string(),
        "time_window": {"type": "string", "enum": list(get_args(TimeWindow))},
        "in_scope": {"type": "boolean"},
        "needs_clarification": {"type": "boolean"},
        "clarification_question": _nullable_string(),
        "suggested_skills": {"type": "array", "items": {"type": "string", "enum": list(INTENT_SKILLS)}},
    }
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


class IntentClassifier:
    def __init__(self, settings: Settings, llm: LLM) -> None:
        self.s = settings
        self.llm = llm
        self.schema = classification_schema()

    def classify(self, question: str, usage: UsageMeter) -> IntentClassification | None:
        """Classify the (already redacted) question. Returns None on any failure."""
        try:
            response = self.llm.create(
                model=self.s.intent_model,
                max_tokens=self.s.intent_max_tokens,
                system=INTENT_CLASSIFIER_SYSTEM,
                output_config={"effort": self.s.intent_effort,
                               "format": {"type": "json_schema", "schema": self.schema}},
                messages=[{"role": "user",
                           "content": f"<question>\n{_CLOSE_TAG.sub('&lt;/question', question)}\n</question>"}],
            )
            usage.add(getattr(response, "usage", None))  # first, so failed calls still count
            if response.stop_reason in ("refusal", "max_tokens"):
                log.warning("intent_classifier_fallback", reason=response.stop_reason)
                return None
            text = next((getattr(b, "text", None) for b in (getattr(response, "content", None) or [])
                         if getattr(b, "type", None) == "text"), None)
            if not isinstance(text, str):
                raise ValueError("no text block in classifier response")
            cls = IntentClassification.model_validate_json(text)
        except Exception as exc:  # any failure -> regex-only; the request never fails here
            log.warning("intent_classifier_fallback", reason=type(exc).__name__, error=str(exc)[:300])
            return None
        cls.suggested_skills = [s for s in dict.fromkeys(cls.suggested_skills) if s in INTENT_SKILLS]
        return cls
