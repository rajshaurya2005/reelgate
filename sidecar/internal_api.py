"""Internal Control API facade composing system, account, and job routes."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse

from sidecar.interfaces.internal_common import InternalSecretMiddleware, error_response
from sidecar.interfaces.internal_routes_accounts import build_account_routes
from sidecar.interfaces.internal_routes_jobs import build_job_routes
from sidecar.interfaces.internal_routes_system import build_system_routes
from sidecar.orchestrator import Orchestrator
from sidecar.security import SidecarError, redact_text

logger = logging.getLogger("sidecar.internal_api")


def create_internal_app(
    orchestrator: Orchestrator,
    *,
    on_shutdown_request: Callable[[], None] | None = None,
) -> Any:
    routes = [
        *build_system_routes(orchestrator, on_shutdown_request=on_shutdown_request),
        *build_account_routes(orchestrator),
        *build_job_routes(orchestrator),
    ]

    async def handle_exception(_request: Request, exc: Exception) -> JSONResponse:
        if isinstance(exc, SidecarError):
            return error_response(exc)
        logger.exception("Unhandled internal API exception")
        return JSONResponse(
            {
                "error": {
                    "code": "INTERNAL_ERROR",
                    "message": redact_text(str(exc)) or "Internal server error.",
                    "details": {},
                }
            },
            status_code=500,
        )

    app = Starlette(routes=routes, exception_handlers={Exception: handle_exception})
    return InternalSecretMiddleware(app, orchestrator.config.internal_secret)


__all__ = ["InternalSecretMiddleware", "create_internal_app"]
