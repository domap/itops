"""In-memory stand-ins for OpenSearch, Bedrock embeddings and Claude."""

from __future__ import annotations

import copy
import hashlib
import math
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from itops_agent.agents.llm import LLMError
from itops_agent.config import Settings
from itops_agent.models import DocType, KnowledgeDocument, SourceSystem

DIMS = 1024
NOW = datetime.now(UTC)


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


class FakeEmbedder:
    """Hashed bag-of-words, L2-normalised: similar text -> similar vectors."""

    def embed(self, text: str) -> list[float]:
        vec = [0.0] * DIMS
        for tok in _tokens(text):
            vec[int(hashlib.md5(tok.encode()).hexdigest(), 16) % DIMS] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]


def _get(doc: dict[str, Any], field: str) -> Any:
    return doc.get(field)


def _matches(doc: dict[str, Any], clause: dict[str, Any]) -> bool:
    if "terms" in clause:
        (field, values), = clause["terms"].items()
        val = _get(doc, field)
        vals = val if isinstance(val, list) else [val]
        return any(v in values for v in vals)
    if "term" in clause:
        (field, value), = clause["term"].items()
        val = _get(doc, field)
        return value in val if isinstance(val, list) else val == value
    if "range" in clause:
        (field, rng), = clause["range"].items()
        val = _get(doc, field)
        if val is None:
            return False
        ts = datetime.fromisoformat(str(val))
        if "gte" in rng and ts < datetime.fromisoformat(rng["gte"]):
            return False
        return not ("lte" in rng and ts > datetime.fromisoformat(rng["lte"]))
    if "bool" in clause:
        return all(_matches(doc, c) for c in clause["bool"].get("filter", []))
    return True


def _query_strings(node: Any) -> list[str]:
    """Every query string inside multi_match / match_phrase / term clauses."""
    if isinstance(node, list):
        return [s for n in node for s in _query_strings(n)]
    if isinstance(node, dict):
        out = []
        for key, val in node.items():
            if key in ("query",) and isinstance(val, str):
                out.append(val)
            elif key in ("term", "match_phrase") and isinstance(val, dict):
                out += [v if isinstance(v, str) else v.get("query", "") for v in val.values()]
            elif key not in ("fields",):
                out += _query_strings(val)
        return out
    return []


class FakeSearchBackend:
    def __init__(self, docs: list[KnowledgeDocument], embedder: FakeEmbedder) -> None:
        self.embedder = embedder
        self.docs: list[dict[str, Any]] = []
        for d in docs:
            src = d.model_dump(mode="json", exclude_none=True)
            src["embedding"] = embedder.embed(f"{d.title}\n{d.body}")
            self.docs.append(src)
        self.calls: list[dict[str, Any]] = []
        self.fail = False

    def _hit(self, src: dict[str, Any], score: float) -> dict[str, Any]:
        out = {k: v for k, v in src.items() if k != "embedding"}
        return {"_id": src["chunk_id"], "_score": score, "_source": out}

    def search(self, index: str, body: dict[str, Any], params: dict[str, Any] | None = None) -> dict[str, Any]:
        if self.fail:
            raise ConnectionError("opensearch unavailable")
        self.calls.append(body)
        q = body["query"]
        size = body.get("size", 10)
        if "knn" in q:
            spec = q["knn"]["embedding"]
            filters = spec.get("filter", {}).get("bool", {}).get("filter", [])
            scored = []
            for d in self.docs:
                if all(_matches(d, c) for c in filters):
                    cos = sum(a * b for a, b in zip(spec["vector"], d["embedding"], strict=True))
                    scored.append(((1 + cos) / 2, d))
            scored.sort(key=lambda x: x[0], reverse=True)
            return {"hits": {"hits": [self._hit(d, s) for s, d in scored[:size]]}}

        b = q["bool"]
        filters = b.get("filter", [])
        candidates = [d for d in self.docs if all(_matches(d, c) for c in filters)]
        must_not = b.get("must_not", [])
        candidates = [d for d in candidates if not any(_matches(d, c) for c in must_not)]
        should = b.get("should", [])
        textual = any("multi_match" in c or "match_phrase" in c for c in should)
        if not textual:  # structured lookup: filters, optionally OR-ed should clauses
            if should:
                candidates = [d for d in candidates if any(_matches(d, c) for c in should)]
            return {"hits": {"hits": [self._hit(d, 1.0) for d in candidates[:size]]}}
        q_tokens = set(_tokens(" ".join(_query_strings(b["should"]))))
        scored = []
        for d in candidates:
            overlap = len(q_tokens & set(_tokens(f"{d.get('record_id', '')} {d['title']} {d['body']} "
                                                 f"{' '.join(d.get('related_ids', []))}")))
            if overlap:
                scored.append((float(overlap), d))
        scored.sort(key=lambda x: x[0], reverse=True)
        return {"hits": {"hits": [self._hit(d, s) for s, d in scored[:size]]}}


# ------------------------------------------------------------------ Claude

def text_block(text: str, citations: list[dict[str, Any]] | None = None) -> SimpleNamespace:
    cites = [SimpleNamespace(type="search_result_location", **c) for c in (citations or [])]
    return SimpleNamespace(type="text", text=text, citations=cites or None)


def tool_use(name: str, tool_input: dict[str, Any], tid: str = "toolu_1") -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", name=name, input=tool_input, id=tid)


def message(content: list[Any], stop_reason: str = "end_turn") -> SimpleNamespace:
    usage = SimpleNamespace(input_tokens=100, output_tokens=50, cache_read_input_tokens=0,
                            cache_creation_input_tokens=0)
    return SimpleNamespace(content=content, stop_reason=stop_reason, usage=usage)


class ScriptedLLM:
    """Returns responses from per-model scripts. A script item may be a callable(params) -> message.

    Intent classifier requests (``output_config.format`` present) go to the ``intent`` script and are
    recorded in ``intent_requests``, so ``requests`` indices are unchanged. An empty intent script raises
    LLMError: the Support Agent then falls back to regex-only analysis.
    """

    def __init__(self, settings: Settings,
                 support: list[Any] | None = None, summary: list[Any] | None = None,
                 intent: list[Any] | None = None) -> None:
        self.s = settings
        self.scripts = {"support": list(support or []), "summary": list(summary or []),
                        "intent": list(intent or [])}
        self.requests: list[dict[str, Any]] = []
        self.intent_requests: list[dict[str, Any]] = []

    def create(self, **params: Any) -> Any:
        if "format" in params.get("output_config", {}):
            self.intent_requests.append(copy.deepcopy(params))
            if not self.scripts["intent"]:
                raise LLMError("no scripted intent response")
            kind = "intent"
        else:
            self.requests.append(copy.deepcopy(params))  # snapshot, like serialising the HTTP body
            kind = "support" if "tools" in params else "summary"
            if not self.scripts[kind]:
                raise AssertionError(f"no scripted {kind} response left")
        item = self.scripts[kind].pop(0)
        if isinstance(item, Exception):
            raise item
        return item(params) if isinstance(item, Callable) else item


# ------------------------------------------------------------------ corpus

def corpus() -> list[KnowledgeDocument]:
    def doc(**kw: Any) -> KnowledgeDocument:
        kw.setdefault("parent_id", kw["chunk_id"].split("#")[0])
        kw.setdefault("updated_at", NOW - timedelta(days=10))
        if kw.get("record_id"):
            kw.setdefault("record_number", kw["record_id"].split("-")[1])
        return KnowledgeDocument(**kw)

    ivanti = SourceSystem.IVANTI
    return [
        doc(chunk_id="ivanti:INC-10234#0", source_system=ivanti, doc_type=DocType.INCIDENT,
            record_id="INC-10234", title="Checkout service returning 502 errors",
            body="Users report HTTP 502 bad gateway from the checkout service behind the load balancer. "
                 "Resolution: connection pool exhausted on the payments database; restarted pgbouncer and "
                 "raised pool size.",
            status="resolved", priority="2", service="Checkout", category="Application", owner_team="Web Ops",
            related_ids=["PRB-512"], url="https://ivanti.example.com/Incident/10234"),
        doc(chunk_id="ivanti:PRB-512#0", source_system=ivanti, doc_type=DocType.PROBLEM,
            record_id="PRB-512", title="Recurring pgbouncer pool exhaustion on payments database",
            body="Known error: pgbouncer default pool size too small for peak checkout traffic. "
                 "Workaround: restart pgbouncer. Permanent fix delivered by CHG-3301.",
            status="active", known_error=True, priority="2", service="Payments",
            related_ids=["INC-10234", "CHG-3301"]),
        doc(chunk_id="ivanti:CHG-3301#0", source_system=ivanti, doc_type=DocType.CHANGE,
            record_id="CHG-3301", title="Increase pgbouncer pool size on payments database",
            body="Change to raise default_pool_size from 20 to 80 on the payments pgbouncer. Implemented.",
            status="implemented", service="Payments", related_ids=["PRB-512"]),
        doc(chunk_id="confluence:777#0", source_system=SourceSystem.CONFLUENCE, doc_type=DocType.SOP,
            title="Runbook: restart pgbouncer safely", breadcrumb="Runbook: restart pgbouncer safely > Steps",
            body="1. Drain traffic from the node. 2. Run systemctl restart pgbouncer. "
                 "3. Verify connections with SHOW POOLS. Requires an emergency change for production.",
            url="https://wiki.example.com/777"),
        doc(chunk_id="sharepoint:old#0", source_system=SourceSystem.SHAREPOINT, doc_type=DocType.SOP,
            title="Legacy VPN reset procedure", body="Reset the VPN concentrator using the legacy console.",
            updated_at=NOW - timedelta(days=900)),
        doc(chunk_id="ivanti:INC-20001#0", source_system=ivanti, doc_type=DocType.INCIDENT,
            record_id="INC-20001", title="Payroll export failing",
            body="Payroll export job fails with permission denied.", status="active", service="HR Payroll"),
    ]


def settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {"rerank_enabled": False, "min_vector_score": 0.6, "refusal_fallback_models": [],
                            "embedding_dimensions": DIMS}
    base.update(overrides)
    return Settings(_env_file=None, **base)
