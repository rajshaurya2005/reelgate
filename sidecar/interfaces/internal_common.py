"""Shared Internal Control API response helpers and X-Internal-Secret middleware."""

from __future__ import annotations

import json
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse

from sidecar.security import SidecarError, constant_time_equals


def error_response(exc: SidecarError) -> JSONResponse:
    return JSONResponse(exc.to_internal_error(), status_code=exc.http_status)


def bad_json_response() -> JSONResponse:
    return JSONResponse(
        {
            "error": {
                "code": "INVALID_JSON",
                "message": "Request body must be valid JSON.",
                "details": {},
            }
        },
        status_code=400,
    )


async def read_json_body(request: Request, *, allow_empty: bool = False) -> dict[str, Any]:
    raw = await request.body()
    if not raw.strip():
        if allow_empty:
            return {}
        raise ValueError("empty")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("JSON body must be an object")
    return data


class InternalSecretMiddleware:
    def __init__(self, app: Any, secret: str) -> None:
        self.app = app
        self.secret = secret

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive=receive)
        header = request.headers.get("x-internal-secret")
        if not constant_time_equals(header, self.secret):
            resp = JSONResponse(
                {
                    "error": {
                        "code": "UNAUTHORIZED",
                        "message": "Invalid or missing X-Internal-Secret header.",
                        "details": {},
                    }
                },
                status_code=401,
            )
            await resp(scope, receive, send)
            return
        await self.app(scope, receive, send)
