"""Entra ID access-token verification (AD-13).

This module is the only reader of the `Authorization` header. It turns a verified Entra v2
access token into a `UserContext(user_id=oid, roles)`. Missing or invalid tokens raise a 401
`AuthError`; a valid token without the required client, scope or role raises a 403.

`ITOPS_AUTH_MODE=disabled` is a local-only bypass: it is accepted only with `ITOPS_ENV=local`
(checked at startup by `validate_auth_settings`) and every caller becomes `UserContext("dev")`.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Any

import jwt
from fastapi import Depends, Request
from fastapi.concurrency import run_in_threadpool

from itops_agent.config import Settings, get_settings
from itops_agent.models import UserContext
from itops_agent.observability.logging import get_logger

log = get_logger(__name__)

LEEWAY_S = 60
DEV_USER_ID = "dev"


class AuthError(Exception):
    """Authentication (401) or authorization (403) failure, rendered as the API error envelope."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class AuthConfigError(RuntimeError):
    """The auth settings are unsafe or incomplete; the app must not start."""


def _unauthenticated(message: str = "A valid bearer token is required.") -> AuthError:
    return AuthError(401, "unauthenticated", message)


def _forbidden(message: str) -> AuthError:
    return AuthError(403, "forbidden", message)


def validate_auth_settings(settings: Settings) -> None:
    """Fail startup on an unsafe or incomplete auth configuration."""
    problems = settings.auth_config_problems()
    if problems:
        raise AuthConfigError("Invalid auth configuration: " + "; ".join(problems))
    if settings.auth_mode == "disabled":
        log.warning("auth_disabled", env=settings.env,
                    message="ITOPS_AUTH_MODE=disabled: every request runs as user 'dev'. Local use only.")


def issuer_for(tenant_id: str) -> str:
    return f"https://login.microsoftonline.com/{tenant_id}/v2.0"


@lru_cache
def jwks_client(tenant_id: str) -> jwt.PyJWKClient:
    """One cached key client per tenant. PyJWT caches keys and refetches once on an unknown `kid`."""
    return jwt.PyJWKClient(f"https://login.microsoftonline.com/{tenant_id}/discovery/v2.0/keys", cache_keys=True,
                           timeout=5)


def verify_token(token: str, settings: Settings) -> UserContext:
    """Verify an Entra v2 access token. Blocking (the key fetch does network I/O): call it in a threadpool."""
    tenant = settings.auth_tenant_id
    if not tenant or not settings.auth_audience:
        raise _unauthenticated("Token verification is not configured.")

    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError:
        raise _unauthenticated() from None
    if header.get("alg") != "RS256":
        raise _unauthenticated()

    try:
        signing_key = jwks_client(tenant).get_signing_key_from_jwt(token)
    except jwt.PyJWKClientConnectionError as exc:
        # Entra key endpoint unreachable: not the caller's fault, so no sign-in recovery (503, not 401).
        log.error("auth_jwks_unreachable", error=str(exc))
        raise AuthError(503, "auth_unavailable",
                        "Sign-in verification is temporarily unavailable. Try again shortly.") from None
    except jwt.PyJWKClientError as exc:
        log.warning("auth_signing_key_unavailable", kid=header.get("kid"), error=str(exc))
        raise _unauthenticated() from None
    except jwt.PyJWTError:
        raise _unauthenticated() from None

    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            audience=settings.auth_audience,
            issuer=issuer_for(tenant),
            leeway=LEEWAY_S,
            options={"require": ["exp", "iss", "aud"]},
        )
    except jwt.PyJWTError as exc:
        log.info("auth_token_rejected", reason=type(exc).__name__)
        raise _unauthenticated() from None

    if claims.get("ver") != "2.0" or claims.get("tid") != tenant:
        log.info("auth_token_rejected", reason="ver_or_tid")
        raise _unauthenticated()
    oid = claims.get("oid")
    if not isinstance(oid, str) or not oid:
        log.info("auth_token_rejected", reason="no_oid")
        raise _unauthenticated()

    if claims.get("azp") not in settings.auth_allowed_clients:
        log.info("auth_forbidden", user_id=oid, reason="client")
        raise _forbidden("This client application is not allowed to call the API.")
    scp = claims.get("scp")
    if not isinstance(scp, str) or settings.auth_scope not in scp.split():
        log.info("auth_forbidden", user_id=oid, reason="scope")
        raise _forbidden(f"The sign-in token lacks the {settings.auth_scope} scope.")
    roles = claims.get("roles")
    roles = [r for r in roles if isinstance(r, str)] if isinstance(roles, list) else []
    if settings.auth_role not in roles:
        log.info("auth_forbidden", user_id=oid, reason="role")
        raise _forbidden(f"Your account lacks the {settings.auth_role} role.")

    return UserContext(user_id=oid, roles=roles)


def _bearer_token(request: Request) -> str | None:
    value = request.headers.get("authorization")
    if not value:
        return None
    scheme, _, token = value.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        return None
    return token


async def current_user(request: Request, settings: Annotated[Settings, Depends(get_settings)]) -> UserContext:
    """FastAPI dependency for every /v1/* route."""
    if settings.auth_mode == "disabled":
        if settings.env != "local":  # belt and braces: startup already refuses this combination
            raise _unauthenticated("Authentication is misconfigured.")
        return UserContext(user_id=DEV_USER_ID)
    token = _bearer_token(request)
    if token is None:
        raise _unauthenticated()
    return await run_in_threadpool(verify_token, token, settings)
