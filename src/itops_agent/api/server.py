"""`itops-api` entry point."""

import os
import sys

import uvicorn

from itops_agent.api.auth import AuthConfigError, validate_auth_settings
from itops_agent.config import get_settings


def main() -> None:
    settings = get_settings()
    try:
        validate_auth_settings(settings)
    except AuthConfigError as exc:
        sys.exit(f"itops-api: {exc}")
    # Local runs (the only place auth may be disabled) are never reachable from other machines.
    host = "127.0.0.1" if settings.env == "local" else "0.0.0.0"
    uvicorn.run("itops_agent.api.app:app", host=host, port=int(os.getenv("PORT", "8080")),
                proxy_headers=True, access_log=False)
