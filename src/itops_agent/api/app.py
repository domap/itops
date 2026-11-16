"""HTTP API.

Identity: every /v1/* route requires an Entra ID access token, verified in `api/auth.py`
(AD-13). The verified `oid` is the user id in audit logs and feedback. `ITOPS_AUTH_MODE=disabled`
is a local-only bypass (`ITOPS_ENV=local`). The server generates every `request_id` and returns it
in the `X-Request-Id` response header; a client-sent `X-Request-Id` is ignored.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from itops_agent import __version__
from itops_agent.api.auth import AuthError, current_user, validate_auth_settings
from itops_agent.config import Settings, get_settings
from itops_agent.container import get_orchestrator
from itops_agent.models import AgentAnswer, UserContext
from itops_agent.observability.logging import configure_logging, get_logger
from itops_agent.orchestrator import Orchestrator

configure_logging(get_settings().log_level)
log = get_logger(__name__)

REQUEST_ID_HEADER = "X-Request-Id"


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=8000)
    # True when the question is the engineer's reply to a clarification: never asked again (one round only).
    clarification_reply: bool = False


class FeedbackRequest(BaseModel):
    request_id: str
    rating: Literal["up", "down"]
    comment: str | None = Field(default=None, max_length=2000)


def request_id_of(request: Request) -> str:
    return getattr(request.state, "request_id", None) or uuid.uuid4().hex


open_router = APIRouter()
v1 = APIRouter(prefix="/v1", dependencies=[Depends(current_user)])


@open_router.get("/healthz")
def healthz(settings: Annotated[Settings, Depends(get_settings)]) -> dict[str, str]:
    body = {"status": "ok"}
    if settings.env == "local":
        body["version"] = __version__
    return body


@v1.post("/ask", response_model=AgentAnswer)
async def ask(
    body: AskRequest,
    request: Request,
    user: Annotated[UserContext, Depends(current_user)],
    orchestrator: Annotated[Orchestrator, Depends(get_orchestrator)],
) -> AgentAnswer:
    return await run_in_threadpool(orchestrator.ask, body.question, user, request_id_of(request),
                                   body.clarification_reply)


@v1.post("/feedback", status_code=202)
def feedback(body: FeedbackRequest, user: Annotated[UserContext, Depends(current_user)]) -> dict[str, str]:
    # Logged as a structured event; ship logs to your analytics store to track answer quality.
    log.info("feedback", request_id=body.request_id, rating=body.rating, comment=body.comment,
             user_id=user.user_id)
    return {"status": "accepted"}


def create_app(settings: Settings | None = None) -> FastAPI:
    explicit = settings is not None
    settings = settings or get_settings()
    local = settings.env == "local"

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # Refuses ITOPS_AUTH_MODE=disabled outside ITOPS_ENV=local and an incomplete entra config.
        validate_auth_settings(settings)
        yield

    application = FastAPI(
        title="Agentic IT Ops Assistant",
        version=__version__,
        lifespan=lifespan,
        docs_url="/docs" if local else None,
        redoc_url=None,
        openapi_url="/openapi.json" if local else None,
    )

    @application.middleware("http")
    async def assign_request_id(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        # Always server-generated: a client X-Request-Id is ignored.
        request.state.request_id = uuid.uuid4().hex
        response = await call_next(request)
        response.headers[REQUEST_ID_HEADER] = request.state.request_id
        return response

    @application.exception_handler(AuthError)
    async def auth_error_handler(request: Request, exc: AuthError) -> JSONResponse:
        headers = {"WWW-Authenticate": "Bearer"} if exc.status_code == 401 else None
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message, "request_id": request_id_of(request)}},
            headers=headers,
        )

    if explicit:
        # Dependencies must see the same settings the startup guard validated.
        application.dependency_overrides[get_settings] = lambda: settings
    application.include_router(open_router)
    application.include_router(v1)
    return application


app = create_app()
