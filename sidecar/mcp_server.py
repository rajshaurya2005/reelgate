"""Stateless Streamable HTTP MCP server facade mounted at /mcp."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.routing import Route

from sidecar.interfaces.mcp_middleware import MCPTransportSecurityMiddleware
from sidecar.interfaces.mcp_schemas import JOB_STATUS_ENUM, JOB_STATUS_SCHEMA, SERVER_INSTRUCTIONS
from sidecar.interfaces.mcp_tools import TOOLS, create_mcp_server
from sidecar.orchestrator import Orchestrator


def create_mcp_asgi_app(orchestrator: Orchestrator) -> Any:
    mcp_server = create_mcp_server(orchestrator)
    session_manager = StreamableHTTPSessionManager(
        app=mcp_server,
        json_response=True,
        stateless=True,
        security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @asynccontextmanager
    async def lifespan(_app: Starlette):
        async with session_manager.run():
            yield

    async def handle_mcp(scope: dict[str, Any], receive: Any, send: Any) -> None:
        await session_manager.handle_request(scope, receive, send)

    class _MCPASGIApp:
        async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
            await handle_mcp(scope, receive, send)

    inner = Starlette(
        routes=[Route("/mcp", endpoint=_MCPASGIApp(), methods=["GET", "POST", "DELETE"])],
        lifespan=lifespan,
    )
    return MCPTransportSecurityMiddleware(inner, orchestrator)


__all__ = [
    "JOB_STATUS_ENUM",
    "JOB_STATUS_SCHEMA",
    "SERVER_INSTRUCTIONS",
    "TOOLS",
    "MCPTransportSecurityMiddleware",
    "create_mcp_asgi_app",
    "create_mcp_server",
]
