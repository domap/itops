"""Optional Amazon Bedrock Guardrails check (ApplyGuardrail API) on input and output."""

from __future__ import annotations

from typing import Literal, Protocol

import boto3

from itops_agent.config import Settings
from itops_agent.observability.logging import get_logger

log = get_logger(__name__)


class ContentGuard(Protocol):
    def check(self, text: str, source: Literal["INPUT", "OUTPUT"]) -> str | None:
        """Returns a block reason, or None when the text is allowed."""


class NoopGuard:
    def check(self, text: str, source: Literal["INPUT", "OUTPUT"]) -> str | None:
        return None


class BedrockGuardrail:
    def __init__(self, settings: Settings) -> None:
        session = boto3.Session(profile_name=settings.aws_profile, region_name=settings.aws_region)
        self._client = session.client("bedrock-runtime")
        self._id = settings.bedrock_guardrail_id
        self._version = settings.bedrock_guardrail_version

    def check(self, text: str, source: Literal["INPUT", "OUTPUT"]) -> str | None:
        try:
            resp = self._client.apply_guardrail(
                guardrailIdentifier=self._id, guardrailVersion=self._version, source=source,
                content=[{"text": {"text": text[:25000]}}])
        except Exception as exc:  # fail open on guardrail outage, but log loudly
            log.error("guardrail_unavailable", error=str(exc))
            return None
        if resp.get("action") == "GUARDRAIL_INTERVENED":
            return "The request was blocked by the content policy."
        return None


def build_guard(settings: Settings) -> ContentGuard:
    return BedrockGuardrail(settings) if settings.bedrock_guardrail_id else NoopGuard()
