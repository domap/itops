"""Entra token verification, auth bypass guards, request ids and /healthz (AD-13).

Offline: a locally generated RSA key pair signs the test tokens and a fake JWKS replaces the
Microsoft key endpoint.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm

from itops_agent.api import auth, server
from itops_agent.api.app import create_app
from itops_agent.api.auth import AuthConfigError, validate_auth_settings, verify_token
from itops_agent.config import Settings
from itops_agent.container import get_orchestrator
from itops_agent.models import AgentAnswer, AnswerStatus, UserContext

TENANT = "11111111-1111-1111-1111-111111111111"
AUDIENCE = "22222222-2222-2222-2222-222222222222"
SPA = "33333333-3333-3333-3333-333333333333"
OID = "44444444-4444-4444-4444-444444444444"
KID = "test-key-1"

PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests build Settings explicitly; a developer's ITOPS_* shell vars must not leak in."""
    import os

    for name in list(os.environ):
        if name.startswith("ITOPS_"):
            monkeypatch.delenv(name)


def entra_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "env": "dev", "auth_mode": "entra", "auth_tenant_id": TENANT, "auth_audience": AUDIENCE,
        "auth_allowed_clients": [SPA],
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


def claims(**overrides: Any) -> dict[str, Any]:
    now = int(time.time())
    base: dict[str, Any] = {
        "aud": AUDIENCE, "iss": f"https://login.microsoftonline.com/{TENANT}/v2.0", "tid": TENANT,
        "ver": "2.0", "azp": SPA, "oid": OID, "scp": "User.Read access_as_user", "roles": ["ITOps.User"],
        "iat": now, "nbf": now, "exp": now + 3600, "name": "Jane Doe",
    }
    base.update(overrides)
    return {k: v for k, v in base.items() if v is not None}


def sign(payload: dict[str, Any], key: Any = PRIVATE_KEY, kid: str = KID, alg: str = "RS256") -> str:
    return jwt.encode(payload, key, algorithm=alg, headers={"kid": kid})


class FakeJWKS:
    """Counts fetches of the (fake) Microsoft key endpoint."""

    def __init__(self) -> None:
        jwk = RSAAlgorithm.to_jwk(PRIVATE_KEY.public_key(), as_dict=True)
        self.data = {"keys": [{**jwk, "kid": KID, "use": "sig", "alg": "RS256"}]}
        self.fetches = 0

    def fetch(self) -> dict[str, Any]:
        self.fetches += 1
        return self.data


@pytest.fixture
def jwks(monkeypatch: pytest.MonkeyPatch) -> FakeJWKS:
    fake = FakeJWKS()
    client = jwt.PyJWKClient("https://login.microsoftonline.com/fake/discovery/v2.0/keys", cooldown_duration=0)
    monkeypatch.setattr(client, "fetch_data", fake.fetch)
    monkeypatch.setattr(auth, "jwks_client", lambda tenant: client)
    return fake


class StubOrchestrator:
    def __init__(self) -> None:
        self.calls: list[tuple[str, UserContext, str]] = []

    def ask(self, question: str, user: UserContext, request_id: str,
            clarification_reply: bool = False) -> AgentAnswer:
        self.calls.append((question, user, request_id))
        return AgentAnswer(request_id=request_id, status=AnswerStatus.ANSWERED, question=question, answer_markdown="ok")


@pytest.fixture
def orchestrator() -> StubOrchestrator:
    return StubOrchestrator()


def make_client(settings: Settings, orch: StubOrchestrator) -> TestClient:
    app = create_app(settings)  # also overrides get_settings with these settings
    app.dependency_overrides[get_orchestrator] = lambda: orch
    return TestClient(app)


@pytest.fixture
def client(jwks: FakeJWKS, orchestrator: StubOrchestrator) -> Iterator[TestClient]:
    with make_client(entra_settings(), orchestrator) as c:
        yield c


def ask(client: TestClient, token: str | None = None, headers: dict[str, str] | None = None) -> Any:
    h = dict(headers or {})
    if token is not None:
        h["Authorization"] = f"Bearer {token}"
    return client.post("/v1/ask", json={"question": "checkout 502"}, headers=h)


def assert_envelope(r: Any, status: int, code: str) -> None:
    assert r.status_code == status
    err = r.json()["error"]
    assert err["code"] == code and err["message"]
    assert err["request_id"] == r.headers["X-Request-Id"]
    if status == 401:
        assert r.headers["WWW-Authenticate"] == "Bearer"
    else:
        assert "WWW-Authenticate" not in r.headers


# --- valid token ---------------------------------------------------------------------------

def test_valid_token_succeeds_as_oid(client: TestClient, orchestrator: StubOrchestrator) -> None:
    r = ask(client, sign(claims()))
    assert r.status_code == 200 and r.json()["status"] == "answered"
    _, user, request_id = orchestrator.calls[0]
    assert user.user_id == OID and user.roles == ["ITOps.User"]
    assert r.json()["request_id"] == request_id == r.headers["X-Request-Id"]


def test_feedback_requires_auth(client: TestClient) -> None:
    body = {"request_id": "x", "rating": "up"}
    assert_envelope(client.post("/v1/feedback", json=body), 401, "unauthenticated")
    ok = client.post("/v1/feedback", json=body, headers={"Authorization": f"Bearer {sign(claims())}"})
    assert ok.status_code == 202


def test_leeway_accepts_slightly_expired(client: TestClient) -> None:
    now = int(time.time())
    assert ask(client, sign(claims(exp=now - 30, nbf=now - 3600, iat=now - 3600))).status_code == 200


# --- 401 -----------------------------------------------------------------------------------

def hs256_token() -> str:
    return jwt.encode(claims(), "a-shared-secret-of-sufficient-length-1234", algorithm="HS256",
                      headers={"kid": KID})


def none_alg_token() -> str:
    return jwt.encode(claims(), None, algorithm="none", headers={"kid": KID})  # type: ignore[arg-type]


@pytest.mark.parametrize("header", [
    None,
    "Bearer",
    "Basic dXNlcjpwYXNz",
    "Bearer not-a-jwt",
    "Bearer a.b.c",
])
def test_missing_or_garbage_token_is_401(client: TestClient, header: str | None) -> None:
    headers = {"Authorization": header} if header else {}
    assert_envelope(client.post("/v1/ask", json={"question": "q"}, headers=headers), 401, "unauthenticated")


@pytest.mark.parametrize("make_token", [
    lambda: sign(claims(), key=OTHER_KEY),  # bad signature
    hs256_token,
    none_alg_token,
], ids=["bad-signature", "hs256", "none"])
def test_bad_signature_or_alg_is_401(client: TestClient, make_token: Any) -> None:
    assert_envelope(ask(client, make_token()), 401, "unauthenticated")


@pytest.mark.parametrize("override", [
    {"aud": "api://" + AUDIENCE},
    {"aud": "55555555-5555-5555-5555-555555555555"},
    {"iss": "https://login.microsoftonline.com/other-tenant/v2.0"},
    {"iss": f"https://sts.windows.net/{TENANT}/"},
    {"tid": "other-tenant"},
    {"ver": "1.0"},
    {"ver": None},
    {"oid": None},
    {"exp": int(time.time()) - 120},
    {"nbf": int(time.time()) + 600},
], ids=["aud-api-uri", "aud-other", "iss-other", "iss-v1", "tid", "ver-1", "ver-missing", "oid-missing",
        "expired", "not-yet-valid"])
def test_wrong_core_claim_is_401(client: TestClient, override: dict[str, Any]) -> None:
    assert_envelope(ask(client, sign(claims(**override))), 401, "unauthenticated")


def test_unknown_kid_refetches_once_then_401(client: TestClient, jwks: FakeJWKS) -> None:
    assert ask(client, sign(claims())).status_code == 200  # warms the key cache
    before = jwks.fetches
    assert_envelope(ask(client, sign(claims(), kid="rotated-key")), 401, "unauthenticated")
    assert jwks.fetches == before + 1


# --- 403 -----------------------------------------------------------------------------------

@pytest.mark.parametrize(("override", "reason"), [
    ({"azp": "66666666-6666-6666-6666-666666666666"}, "client application is not allowed"),
    ({"azp": None}, "client application is not allowed"),
    ({"scp": "User.Read"}, "lacks the access_as_user scope"),
    ({"scp": "access_as_user_admin"}, "lacks the access_as_user scope"),
    ({"scp": None}, "lacks the access_as_user scope"),
    ({"roles": ["ITOps.Admin"]}, "lacks the ITOps.User role"),
    ({"roles": ["itops.user"]}, "lacks the ITOps.User role"),
    ({"roles": None}, "lacks the ITOps.User role"),
], ids=["azp-other", "azp-missing", "scope-missing", "scope-prefix", "scp-absent", "role-other",
        "role-case", "roles-absent"])
def test_client_scope_role_failures_are_403(client: TestClient, override: dict[str, Any], reason: str) -> None:
    r = ask(client, sign(claims(**override)))
    assert_envelope(r, 403, "forbidden")
    assert reason in r.json()["error"]["message"]


def test_jwks_unreachable_is_503_not_401(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def down() -> dict[str, Any]:
        raise jwt.PyJWKClientConnectionError("Fail to fetch data from the url, err: timed out")

    fresh = jwt.PyJWKClient("https://login.microsoftonline.com/fake/discovery/v2.0/keys")
    monkeypatch.setattr(fresh, "fetch_data", down)
    monkeypatch.setattr(auth, "jwks_client", lambda tenant: fresh)
    r = ask(client, sign(claims()))
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "auth_unavailable"
    assert r.json()["error"]["request_id"] == r.headers["X-Request-Id"]
    assert "WWW-Authenticate" not in r.headers


def test_jwks_client_uses_short_timeout() -> None:
    auth.jwks_client.cache_clear()
    try:
        assert auth.jwks_client(TENANT).timeout == 5
    finally:
        auth.jwks_client.cache_clear()


def test_verify_token_directly(jwks: FakeJWKS) -> None:
    user = verify_token(sign(claims(roles=["ITOps.User", "ITOps.Admin"])), entra_settings())
    assert user == UserContext(user_id=OID, roles=["ITOps.User", "ITOps.Admin"])


# --- request id ----------------------------------------------------------------------------

def test_client_request_id_is_ignored(client: TestClient, orchestrator: StubOrchestrator) -> None:
    r = ask(client, sign(claims()), headers={"X-Request-Id": "client-chosen"})
    assert r.status_code == 200
    server_id = r.headers["X-Request-Id"]
    assert server_id != "client-chosen" and r.json()["request_id"] == server_id
    assert orchestrator.calls[0][2] == server_id


def test_request_id_header_on_open_routes(client: TestClient) -> None:
    r = client.get("/healthz", headers={"X-Request-Id": "client-chosen"})
    assert r.headers["X-Request-Id"] and r.headers["X-Request-Id"] != "client-chosen"


# --- environment guard and bypass ----------------------------------------------------------

def test_bypass_local_runs_as_dev(orchestrator: StubOrchestrator, caplog: pytest.LogCaptureFixture,
                                  capsys: pytest.CaptureFixture[str]) -> None:
    settings = Settings(_env_file=None, env="local", auth_mode="disabled")  # type: ignore[call-arg]
    with make_client(settings, orchestrator) as c:
        r = ask(c)
    assert r.status_code == 200
    assert orchestrator.calls[0][1].user_id == "dev"
    captured = capsys.readouterr()
    assert "auth_disabled" in captured.out + captured.err + caplog.text


@pytest.mark.parametrize("env", ["dev", "prod", None])
def test_bypass_outside_local_fails_startup(env: str | None, orchestrator: StubOrchestrator) -> None:
    kwargs: dict[str, Any] = {"auth_mode": "disabled"}
    if env:
        kwargs["env"] = env
    settings = Settings(_env_file=None, **kwargs)  # type: ignore[call-arg]
    assert settings.env == (env or "prod")
    with pytest.raises(AuthConfigError, match="ITOPS_ENV=local"), make_client(settings, orchestrator):
        pass


def test_bypass_dependency_refuses_non_local_even_without_startup(orchestrator: StubOrchestrator) -> None:
    settings = Settings(_env_file=None, env="prod", auth_mode="disabled")  # type: ignore[call-arg]
    r = ask(make_client(settings, orchestrator))  # no `with`: lifespan (startup guard) never runs
    assert_envelope(r, 401, "unauthenticated")
    assert orchestrator.calls == []


@pytest.mark.parametrize("missing", ["auth_tenant_id", "auth_audience", "auth_allowed_clients"])
def test_entra_misconfigured_fails_startup(missing: str, orchestrator: StubOrchestrator) -> None:
    settings = entra_settings(**{missing: [] if missing == "auth_allowed_clients" else None})
    with pytest.raises(AuthConfigError, match=f"ITOPS_{missing.upper()}"), make_client(settings, orchestrator):
        pass


def test_default_settings_are_prod_entra() -> None:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.env == "prod" and settings.auth_mode == "entra"
    assert settings.auth_scope == "access_as_user" and settings.auth_role == "ITOps.User"
    with pytest.raises(AuthConfigError):
        validate_auth_settings(settings)


def test_allowed_clients_parse_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ITOPS_AUTH_ALLOWED_CLIENTS", f"{SPA}, other")
    assert Settings(_env_file=None).auth_allowed_clients == [SPA, "other"]  # type: ignore[call-arg]
    monkeypatch.setenv("ITOPS_AUTH_ALLOWED_CLIENTS", f'["{SPA}"]')
    assert Settings(_env_file=None).auth_allowed_clients == [SPA]  # type: ignore[call-arg]


# --- /healthz and docs ---------------------------------------------------------------------

def test_healthz_open_without_version_outside_local(client: TestClient) -> None:
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_docs_only_in_local(orchestrator: StubOrchestrator) -> None:
    with make_client(entra_settings(), orchestrator) as c:
        assert c.get("/docs").status_code == 404
        assert c.get("/openapi.json").status_code == 404
    local = Settings(_env_file=None, env="local", auth_mode="disabled")  # type: ignore[call-arg]
    with make_client(local, orchestrator) as c:
        assert c.get("/docs").status_code == 200
        assert c.get("/openapi.json").status_code == 200
        body = c.get("/healthz").json()
        assert body["status"] == "ok" and "version" in body


# --- config validation ---------------------------------------------------------------------

ZERO = "00000000-0000-0000-0000-000000000000"


@pytest.mark.parametrize(("overrides", "fragment"), [
    ({"auth_tenant_id": ZERO}, "placeholder"),
    ({"auth_audience": ZERO}, "placeholder"),
    ({"auth_allowed_clients": [ZERO]}, "placeholder"),
    ({"auth_audience": f"api://{AUDIENCE}"}, "api://"),
    ({"auth_scope": "  "}, "ITOPS_AUTH_SCOPE"),
    ({"auth_role": ""}, "ITOPS_AUTH_ROLE"),
    ({"auth_tenant_id": "   "}, "ITOPS_AUTH_TENANT_ID"),
    ({"auth_allowed_clients": [" ", ""]}, "ITOPS_AUTH_ALLOWED_CLIENTS"),
], ids=["zero-tenant", "zero-audience", "zero-client", "api-audience", "blank-scope", "empty-role",
        "blank-tenant", "blank-clients"])
def test_entra_bad_values_rejected(overrides: dict[str, Any], fragment: str) -> None:
    problems = entra_settings(**overrides).auth_config_problems()
    assert problems and any(fragment in p for p in problems)
    with pytest.raises(AuthConfigError):
        validate_auth_settings(entra_settings(**overrides))


def test_entra_values_are_stripped() -> None:
    s = entra_settings(auth_tenant_id=f" {TENANT} ", auth_audience=f"{AUDIENCE}\n", auth_allowed_clients=f" {SPA} ")
    assert (s.auth_tenant_id, s.auth_audience, s.auth_allowed_clients) == (TENANT, AUDIENCE, [SPA])
    assert s.auth_config_problems() == []


def test_create_app_dependencies_use_given_settings(orchestrator: StubOrchestrator) -> None:
    local = Settings(_env_file=None, env="local", auth_mode="disabled")  # type: ignore[call-arg]
    app = create_app(local)
    app.dependency_overrides[get_orchestrator] = lambda: orchestrator
    with TestClient(app) as c:
        assert "version" in c.get("/healthz").json()
        assert ask(c).status_code == 200


# --- server entry point ----------------------------------------------------------------------

@pytest.mark.parametrize(("settings_kwargs", "host"), [
    ({"env": "local", "auth_mode": "disabled"}, "127.0.0.1"),
    ({"env": "dev"}, "0.0.0.0"),
    ({"env": "prod"}, "0.0.0.0"),
])
def test_server_binds_by_env(monkeypatch: pytest.MonkeyPatch, settings_kwargs: dict[str, Any], host: str) -> None:
    settings = (Settings(_env_file=None, **settings_kwargs)  # type: ignore[call-arg]
                if settings_kwargs.get("auth_mode") == "disabled" else entra_settings(**settings_kwargs))
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(server, "get_settings", lambda: settings)
    monkeypatch.setattr(server.uvicorn, "run", lambda *a, **kw: calls.append(kw))
    server.main()
    assert calls and calls[0]["host"] == host


def test_server_refuses_bypass_outside_local(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(_env_file=None, env="prod", auth_mode="disabled")  # type: ignore[call-arg]
    monkeypatch.setattr(server, "get_settings", lambda: settings)
    monkeypatch.setattr(server.uvicorn, "run", lambda *a, **kw: pytest.fail("uvicorn must not start"))
    with pytest.raises(SystemExit, match="ITOPS_ENV=local"):
        server.main()
