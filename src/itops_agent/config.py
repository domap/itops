"""Runtime settings. Everything comes from env vars (prefix ITOPS_) or a .env file.

No secrets live here: AWS credentials come from the standard AWS credential chain
(IAM role, SSO profile, env vars). For local testing a Bedrock API key and an OpenSearch
password can be set in the git-ignored .env file.
"""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Annotated, Any, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

PLACEHOLDER_GUID = "00000000-0000-0000-0000-000000000000"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ITOPS_", env_file=".env", extra="ignore")

    # --- AWS ---
    aws_region: str = "us-east-1"
    aws_profile: str | None = None
    # Bedrock API key (local testing). Used for bedrock-runtime calls (Claude, embeddings) instead of
    # IAM credentials. Not supported by bedrock-agent-runtime, so the Bedrock Rerank API still needs IAM.
    bedrock_api_key: SecretStr | None = None

    # --- Claude on Amazon Bedrock ---
    # "mantle" = Bedrock Mantle endpoint (model ids like anthropic.claude-opus-5-5);
    # "runtime" = standard bedrock-runtime API (inference profile ids like us.anthropic.claude-opus-4-6-v1).
    bedrock_endpoint: Literal["mantle", "runtime"] = "mantle"
    # Support Agent gathers + triages evidence; Summary Agent writes the cited answer.
    support_model: str = "anthropic.claude-opus-5-5"
    summary_model: str = "anthropic.claude-opus-5-5"
    # Effort controls thinking depth / token spend. Opus 5.5 defaults to "medium".
    support_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    summary_effort: Literal["low", "medium", "high", "xhigh", "max"] = "high"
    # Client-side refusal fallback chain (Bedrock has no server-side `fallbacks`).
    refusal_fallback_models: list[str] = Field(default_factory=lambda: ["anthropic.claude-opus-4-8"])
    max_agent_iterations: int = 6
    llm_max_tokens: int = 16000
    llm_timeout_s: float = 120.0
    # Intent classifier: one small structured-output call after the regex analyzer (AD-21).
    # false restores regex-only query understanding.
    intent_classifier_enabled: bool = True
    intent_model: str = "anthropic.claude-haiku-5-5"
    intent_effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    intent_max_tokens: int = 2048  # adaptive thinking is on, so leave room beyond the JSON itself
    intent_timeout_s: float = 15.0

    # --- Embeddings / rerank (Bedrock) ---
    embedding_model: str = "amazon.titan-embed-text-v2:0"
    embedding_dimensions: int = 1024
    rerank_enabled: bool = True
    rerank_model_arn: str | None = None  # e.g. arn:aws:bedrock:us-east-1::foundation-model/amazon.rerank-v1:0

    # --- OpenSearch ---
    opensearch_host: str = "localhost"
    opensearch_port: int = 443
    opensearch_service: Literal["es", "aoss"] = "es"  # "aoss" = OpenSearch Serverless
    opensearch_use_ssl: bool = True
    # "sigv4" = AWS IAM (managed domain / Serverless); "basic" = user + password; "none" = local docker
    # with the security plugin disabled.
    opensearch_auth: Literal["sigv4", "basic", "none"] = "sigv4"
    opensearch_user: str | None = None
    opensearch_password: SecretStr | None = None
    opensearch_index: str = "itops-knowledge"
    # "rrf" = client-side reciprocal rank fusion (works everywhere).
    # "pipeline" = OpenSearch hybrid query + normalization search pipeline.
    hybrid_mode: Literal["rrf", "pipeline"] = "rrf"
    hybrid_search_pipeline: str = "itops-hybrid-pipeline"
    rrf_k: int = 60

    # --- Retrieval tuning ---
    candidate_pool: int = 40       # hits fetched per sub-query before rerank
    top_k: int = 8                 # evidence chunks handed to the Summary Agent
    # Relevance gates (tune with eval/): below these a hit is not treated as evidence.
    min_rerank_score: float = 0.2
    min_vector_score: float = 0.7  # OpenSearch cosinesimil score = (1 + cos) / 2
    min_hybrid_score: float = 0.3  # pipeline mode, min-max normalised
    # "Strong source" bars for high confidence. Each applies to the score a hit actually has:
    # relevance (rerank / id / related), else vector score (rrf mode), else hybrid score (pipeline).
    strong_relevance: float = 0.5
    strong_vector_score: float = 0.8
    strong_hybrid_score: float = 0.7
    max_chunks_per_doc: int = 2
    # Whole-record evidence: a selected chunk brings every chunk of its record (same parent_id), in order.
    expand_full_records: bool = True
    max_chunks_per_record: int = 200  # safety cap on chunks fetched for one record
    # Evidence token budget for the Summary Agent. It is a soft target: pinned records and the top-ranked
    # record always go in whole, and the budget grows to fit them, up to the hard ceiling (keep the ceiling
    # below the summary model's context window minus llm_max_tokens and the prompt).
    context_token_budget: int = 60000
    context_token_ceiling: int = 150000
    sop_stale_days: int = 365
    # Recency boost for search results that already passed the relevance gate:
    #   rank = relevance * (floor + (1 - floor) * 0.5 ** (age_days / half_life))
    # so a much better match can still outrank a newer one. Half-life <= 0 disables it for that type.
    # Incidents age from created_at (when it happened); other types from updated_at.
    recency_floor: float = 0.6
    recency_half_life_days_incident: float = 180
    recency_half_life_days_problem: float = 365
    recency_half_life_days_change: float = 30
    recency_half_life_days_sop: float = 0

    # --- Grounding ---
    min_citation_coverage: float = 0.8

    # --- Guardrails ---
    bedrock_guardrail_id: str | None = None
    bedrock_guardrail_version: str = "DRAFT"
    redact_pii: bool = True
    max_question_chars: int = 4000

    log_level: str = "INFO"

    # --- Environment and auth (AD-13) ---
    # "local" binds 127.0.0.1, serves /docs and is the only env where auth may be disabled.
    env: Literal["local", "dev", "prod"] = "prod"
    # "entra" verifies Entra ID access tokens; "disabled" (local only) treats every caller as "dev".
    auth_mode: Literal["entra", "disabled"] = "entra"
    auth_tenant_id: str | None = None
    auth_audience: str | None = None  # the API app's client-ID GUID, never the api:// form
    # azp allow-list (the SPA client ID). Env value: a JSON list or comma-separated ids.
    auth_allowed_clients: Annotated[list[str], NoDecode] = Field(default_factory=list)
    auth_scope: str = "access_as_user"
    auth_role: str = "ITOps.User"

    @field_validator("auth_tenant_id", "auth_audience", "auth_scope", "auth_role", mode="before")
    @classmethod
    def _strip(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value

    @field_validator("auth_allowed_clients", mode="before")
    @classmethod
    def _split_clients(cls, value: Any) -> Any:
        if isinstance(value, str):
            text = value.strip()
            if text.startswith("["):
                value = json.loads(text)
            else:
                return [part.strip() for part in text.split(",") if part.strip()]
        if isinstance(value, list):
            return [str(part).strip() for part in value if str(part).strip()]
        return value

    def auth_config_problems(self) -> list[str]:
        """Startup validation for the auth settings (AD-13). Empty list = OK."""
        if self.auth_mode == "disabled":
            if self.env != "local":
                return [f"ITOPS_AUTH_MODE=disabled is only allowed with ITOPS_ENV=local (ITOPS_ENV={self.env})"]
            return []
        tenant = (self.auth_tenant_id or "").strip()
        audience = (self.auth_audience or "").strip()
        clients = [c.strip() for c in self.auth_allowed_clients if c.strip()]
        problems: list[str] = []
        missing = [name for name, value in (
            ("ITOPS_AUTH_TENANT_ID", tenant),
            ("ITOPS_AUTH_AUDIENCE", audience),
            ("ITOPS_AUTH_ALLOWED_CLIENTS", clients),
        ) if not value]
        if missing:
            problems.append(f"ITOPS_AUTH_MODE=entra requires {', '.join(missing)}")
        placeholders = [name for name, values in (
            ("ITOPS_AUTH_TENANT_ID", [tenant]),
            ("ITOPS_AUTH_AUDIENCE", [audience]),
            ("ITOPS_AUTH_ALLOWED_CLIENTS", clients),
        ) if PLACEHOLDER_GUID in values]
        if placeholders:
            problems.append(f"placeholder all-zero GUID in {', '.join(placeholders)}")
        if audience.lower().startswith("api://"):
            problems.append("ITOPS_AUTH_AUDIENCE must be the API client-ID GUID, not the api:// form")
        if not self.auth_scope.strip():
            problems.append("ITOPS_AUTH_SCOPE must not be empty")
        if not self.auth_role.strip():
            problems.append("ITOPS_AUTH_ROLE must not be empty")
        return problems


@lru_cache
def get_settings() -> Settings:
    return Settings()
