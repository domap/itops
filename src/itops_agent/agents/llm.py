"""Claude on Amazon Bedrock (Messages API via the Mantle endpoint or the standard bedrock-runtime API)."""

from __future__ import annotations

from typing import Any, Protocol

import anthropic
from anthropic import AnthropicBedrock, AnthropicBedrockMantle, BetaFallbackState, BetaRefusalFallbackMiddleware

from itops_agent.config import Settings
from itops_agent.observability.logging import get_logger

log = get_logger(__name__)


class LLMError(RuntimeError):
    """Raised for failures the caller should turn into a graceful degraded answer."""


class LLM(Protocol):
    def create(self, **params: Any) -> Any: ...


class UsageMeter:
    """Accumulates token usage across every call made while answering one question."""

    def __init__(self) -> None:
        self.totals: dict[str, int] = {"input_tokens": 0, "output_tokens": 0,
                                       "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, "calls": 0}

    def add(self, usage: Any) -> None:
        if usage is None:
            return
        self.totals["calls"] += 1
        for key in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
            self.totals[key] += int(getattr(usage, key, 0) or 0)


class BedrockClaude:
    """Thin wrapper: one place for client config, fallbacks and error mapping."""

    def __init__(self, settings: Settings, *, fallback_models: list[str] | None = None,
                 timeout: float | None = None, max_retries: int = 3) -> None:
        # None = use settings; [] = no refusal-fallback middleware (e.g. the intent classifier, AD-21).
        models = settings.refusal_fallback_models if fallback_models is None else fallback_models
        middleware = []
        if models:
            # Bedrock has no server-side `fallbacks`; the SDK middleware retries a
            # refused request on the next model in the chain.
            middleware.append(BetaRefusalFallbackMiddleware([{"model": m} for m in models]))
        api_key = settings.bedrock_api_key.get_secret_value() if settings.bedrock_api_key else None
        # "mantle" is the default; "runtime" uses the standard bedrock-runtime API, which some
        # accounts can reach for models that Mantle doesn't expose to them.
        client_cls = AnthropicBedrockMantle if settings.bedrock_endpoint == "mantle" else AnthropicBedrock
        self._client = client_cls(
            aws_region=settings.aws_region,
            # A Bedrock API key (local testing) takes the place of IAM credentials.
            aws_profile=None if api_key else settings.aws_profile,
            api_key=api_key,
            timeout=settings.llm_timeout_s if timeout is None else timeout,
            max_retries=max_retries,  # SDK retries 408/409/429/5xx and connection errors with backoff
            middleware=middleware or None,
        )

    def create(self, **params: Any) -> Any:
        try:
            with BetaFallbackState():
                return self._client.beta.messages.create(**params)
        except anthropic.BadRequestError as exc:
            log.error("llm_bad_request", error=exc.message)
            raise LLMError(f"Model request rejected: {exc.message}") from exc
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
            log.error("llm_auth_error", error=str(exc))
            raise LLMError(
                "Not authorised to call Claude on Bedrock - check IAM permissions and model access."
            ) from exc
        except anthropic.NotFoundError as exc:
            raise LLMError(f"Model not found or not enabled in this region: {params.get('model')}") from exc
        except anthropic.RateLimitError as exc:
            raise LLMError("Claude is rate limited right now; please retry shortly.") from exc
        except anthropic.APIStatusError as exc:
            raise LLMError(f"Claude service error ({exc.status_code}).") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError("Could not reach Amazon Bedrock.") from exc
