"""ASGI middleware enforcing Host, Origin, Bearer auth, and MCP protocol version checks."""

from __future__ import annotations

from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse

from sidecar.orchestrator import Orchestrator
from sidecar.security import (
    extract_bearer_token,
    has_origin_header,
    is_valid_host,
    is_valid_protocol_version,
)


class MCPTransportSecurityMiddleware:
    def __init__(self, app: Any, orchestrator: Orchestrator) -> None:
        self.app = app
        self.orchestrator = orchestrator

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive=receive)
        if not is_valid_host(request.headers.get("host"), self.orchestrator.config.mcp_port):
            resp = JSONResponse(
                {"error": {"code": "FORBIDDEN_HOST", "message": "Invalid Host header."}},
                status_code=403,
            )
            await resp(scope, receive, send)
            return

        if has_origin_header(request.headers):
            resp = JSONResponse(
                {"error": {"code": "FORBIDDEN_ORIGIN", "message": "Origin header is not allowed."}},
                status_code=403,
            )
            await resp(scope, receive, send)
            return

        token = extract_bearer_token(request.headers.get("authorization"))
        if not self.orchestrator.verify_mcp_token(token):
            resp = JSONResponse(
                {"error": {"code": "UNAUTHORIZED", "message": "Valid Bearer token required."}},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await resp(scope, receive, send)
            return

        proto_version = request.headers.get("mcp-protocol-version")
        if not is_valid_protocol_version(proto_version):
            resp = JSONResponse(
                {
                    "error": {
                        "code": "UNSUPPORTED_PROTOCOL_VERSION",
                        "message": "Unsupported MCP-Protocol-Version header.",
                    }
                },
                status_code=400,
            )
            await resp(scope, receive, send)
            return

        if not self.orchestrator.accepting_mcp:
            resp = JSONResponse(
                {"error": {"code": "SHUTTING_DOWN", "message": "Server is shutting down."}},
                status_code=503,
            )
            await resp(scope, receive, send)
            return

        await self.app(scope, receive, send)
