"""AWS-backed clients: OpenSearch (SigV4), Bedrock embeddings, Bedrock rerank.

Each is behind a small Protocol so tests and local runs can use fakes.
"""

from __future__ import annotations

import json
import os
from typing import Any, Protocol

import boto3
from opensearchpy import AWSV4SignerAuth, OpenSearch, RequestsHttpConnection
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from itops_agent.config import Settings
from itops_agent.observability.logging import get_logger

log = get_logger(__name__)


class SearchBackend(Protocol):
    def search(self, index: str, body: dict[str, Any], params: dict[str, Any] | None = None) -> dict[str, Any]: ...


class Embedder(Protocol):
    def embed(self, text: str) -> list[float]: ...


class Reranker(Protocol):
    def rerank(self, query: str, texts: list[str], top_n: int) -> list[tuple[int, float]]: ...


def _boto_session(settings: Settings) -> boto3.Session:
    if settings.bedrock_api_key:
        # botocore picks this up for services that accept bearer auth (bedrock-runtime).
        os.environ["AWS_BEARER_TOKEN_BEDROCK"] = settings.bedrock_api_key.get_secret_value()
    return boto3.Session(profile_name=settings.aws_profile, region_name=settings.aws_region)


class OpenSearchBackend:
    """Amazon OpenSearch Service ("es") or OpenSearch Serverless ("aoss") with IAM auth,
    or a self-managed / local cluster with basic auth or no auth."""

    def __init__(self, settings: Settings) -> None:
        auth: Any = None
        if settings.opensearch_auth == "sigv4":
            creds = _boto_session(settings).get_credentials()
            auth = AWSV4SignerAuth(creds, settings.aws_region, settings.opensearch_service)
        elif settings.opensearch_auth == "basic":
            password = settings.opensearch_password.get_secret_value() if settings.opensearch_password else ""
            auth = (settings.opensearch_user or "admin", password)
        self._client = OpenSearch(
            hosts=[{"host": settings.opensearch_host, "port": settings.opensearch_port}],
            http_auth=auth,
            use_ssl=settings.opensearch_use_ssl,
            verify_certs=settings.opensearch_use_ssl,
            connection_class=RequestsHttpConnection,
            timeout=15,
            max_retries=3,
            retry_on_timeout=True,
            pool_maxsize=20,
        )

    @property
    def raw(self) -> OpenSearch:
        return self._client

    def search(self, index: str, body: dict[str, Any], params: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._client.search(index=index, body=body, params=params or {})


class BedrockEmbedder:
    """Amazon Titan Text Embeddings V2 via bedrock-runtime InvokeModel."""

    def __init__(self, settings: Settings) -> None:
        self._client = _boto_session(settings).client("bedrock-runtime")
        self._model = settings.embedding_model
        self._dims = settings.embedding_dimensions
        self._cache: dict[str, list[float]] = {}

    @retry(stop=stop_after_attempt(3), wait=wait_exponential_jitter(multiplier=0.5, max=4), reraise=True)
    def _invoke(self, text: str) -> list[float]:
        resp = self._client.invoke_model(
            modelId=self._model,
            body=json.dumps({"inputText": text[:30000], "dimensions": self._dims, "normalize": True}),
            contentType="application/json",
            accept="application/json",
        )
        return json.loads(resp["body"].read())["embedding"]

    def embed(self, text: str) -> list[float]:
        key = text.strip()
        if key not in self._cache:
            if len(self._cache) > 2048:
                self._cache.clear()
            self._cache[key] = self._invoke(key)
        return self._cache[key]


class BedrockReranker:
    """Bedrock Rerank API (amazon.rerank-v1:0 or cohere.rerank-v3-5:0)."""

    def __init__(self, settings: Settings) -> None:
        if not settings.rerank_model_arn:
            raise ValueError("ITOPS_RERANK_MODEL_ARN is required for BedrockReranker")
        self._client = _boto_session(settings).client("bedrock-agent-runtime")
        self._arn = settings.rerank_model_arn

    @retry(stop=stop_after_attempt(2), wait=wait_exponential_jitter(multiplier=0.5, max=2),
           retry=retry_if_exception_type(Exception), reraise=True)
    def rerank(self, query: str, texts: list[str], top_n: int) -> list[tuple[int, float]]:
        if not texts:
            return []
        resp = self._client.rerank(
            queries=[{"type": "TEXT", "textQuery": {"text": query}}],
            sources=[
                {"type": "INLINE", "inlineDocumentSource": {"type": "TEXT", "textDocument": {"text": t[:4000]}}}
                for t in texts
            ],
            rerankingConfiguration={
                "type": "BEDROCK_RERANKING_MODEL",
                "bedrockRerankingConfiguration": {
                    "numberOfResults": min(top_n, len(texts)),
                    "modelConfiguration": {"modelArn": self._arn},
                },
            },
        )
        return [(r["index"], float(r["relevanceScore"])) for r in resp["results"]]
