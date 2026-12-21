"""Stateless Streamable HTTP MCP server matching docs/CONTRACT.md §5 exactly."""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from typing import Any

import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from sidecar import __version__
from sidecar.db.store import to_mcp_account, to_mcp_job_status
from sidecar.orchestrator import Orchestrator
from sidecar.security import (
    SidecarError,
    extract_bearer_token,
    has_origin_header,
    is_valid_host,
    is_valid_protocol_version,
    redact_text,
)

logger = logging.getLogger("sidecar.mcp")

SERVER_INSTRUCTIONS = (
    "Insta-Agent manages Instagram Reels publishing from YouTube video URLs through a local "
    "approval-gated desktop app. Typical workflow: call list_accounts to discover valid "
    "account_id values and their status/daily_remaining, call inspect_video to verify "
    "compatibility and duplicate status before submission, call submit_reel with a unique "
    "idempotency_key (8-128 chars) to enqueue a job asynchronously, and poll get_job_status "
    "or list_jobs to track progress. Use cancel_job to stop a job that has not started "
    "uploading. Local filesystem paths and account credentials are never exposed."
)

JOB_STATUS_ENUM = [
    "queued",
    "downloading",
    "transcoding",
    "awaiting_approval",
    "uploading",
    "succeeded",
    "failed",
    "rejected",
    "cancelled",
]

JOB_STATUS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "job_id",
        "account_id",
        "canonical_url",
        "status",
        "progress_pct",
        "ig_media_id",
        "ig_permalink",
        "error_code",
        "error_message",
        "created_at",
        "updated_at",
    ],
    "properties": {
        "job_id": {"type": "string"},
        "account_id": {"type": "string"},
        "canonical_url": {"type": "string"},
        "status": {"type": "string", "enum": JOB_STATUS_ENUM},
        "progress_pct": {"type": "integer", "minimum": 0, "maximum": 100},
        "ig_media_id": {"type": ["string", "null"]},
        "ig_permalink": {"type": ["string", "null"]},
        "error_code": {"type": ["string", "null"]},
        "error_message": {"type": ["string", "null"]},
        "created_at": {"type": "string", "format": "date-time"},
        "updated_at": {"type": "string", "format": "date-time"},
    },
    "additionalProperties": False,
}

TOOLS: list[types.Tool] = [
    types.Tool(
        name="list_accounts",
        title="List Instagram Accounts",
        description=(
            "List configured Instagram accounts with opaque account_id, handle, status, "
            "posting mode, cooldown, and remaining daily quota. Does not return credentials "
            "or session data."
        ),
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        output_schema={
            "type": "object",
            "required": ["accounts"],
            "properties": {
                "accounts": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": [
                            "account_id",
                            "label",
                            "handle",
                            "status",
                            "posting_mode",
                            "style_hint",
                            "cooldown_until",
                            "daily_remaining",
                        ],
                        "properties": {
                            "account_id": {"type": "string"},
                            "label": {"type": "string"},
                            "handle": {"type": "string"},
                            "status": {
                                "type": "string",
                                "enum": [
                                    "ready",
                                    "needs_auth",
                                    "challenge_required",
                                    "rate_limited",
                                    "disabled",
                                ],
                            },
                            "posting_mode": {
                                "type": "string",
                                "enum": ["approval_required", "auto_post"],
                            },
                            "style_hint": {"type": ["string", "null"]},
                            "cooldown_until": {"type": ["string", "null"], "format": "date-time"},
                            "daily_remaining": {"type": "integer", "minimum": 0},
                        },
                        "additionalProperties": False,
                    },
                }
            },
            "additionalProperties": False,
        },
        annotations=types.ToolAnnotations(
            title="List Instagram Accounts",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    ),
    types.Tool(
        name="inspect_video",
        title="Inspect YouTube Video",
        description=(
            "Fetch metadata for a YouTube video URL without downloading media or creating a job. "
            "Returns canonical URL, duration, dimensions, aspect ratio, Reel compatibility, "
            "warnings, and accounts where the video was already posted or is in-flight."
        ),
        input_schema={
            "type": "object",
            "required": ["youtube_url"],
            "properties": {
                "youtube_url": {
                    "type": "string",
                    "description": "HTTPS YouTube video URL (watch, shorts, or youtu.be).",
                }
            },
            "additionalProperties": False,
        },
        output_schema={
            "type": "object",
            "required": [
                "video_id",
                "canonical_url",
                "title",
                "duration_sec",
                "width",
                "height",
                "aspect_ratio",
                "reel_compatible",
                "warnings",
                "already_posted_accounts",
            ],
            "properties": {
                "video_id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{11}$"},
                "canonical_url": {"type": "string"},
                "title": {"type": "string"},
                "duration_sec": {"type": "number", "minimum": 0},
                "width": {"type": "integer", "minimum": 0},
                "height": {"type": "integer", "minimum": 0},
                "aspect_ratio": {"type": "string"},
                "reel_compatible": {"type": "boolean"},
                "warnings": {"type": "array", "items": {"type": "string"}},
                "already_posted_accounts": {"type": "array", "items": {"type": "string"}},
            },
            "additionalProperties": False,
        },
        annotations=types.ToolAnnotations(
            title="Inspect YouTube Video",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    ),
    types.Tool(
        name="submit_reel",
        title="Submit Reel Job",
        description=(
            "Enqueue an Instagram Reel publishing job for a YouTube video asynchronously and "
            "return immediately with job_id and initial status. Does not wait for download, "
            "transcoding, approval, or upload; use get_job_status to poll progress."
        ),
        input_schema={
            "type": "object",
            "required": ["account_id", "youtube_url", "caption", "idempotency_key"],
            "properties": {
                "account_id": {
                    "type": "string",
                    "description": "Opaque account ID from list_accounts.",
                },
                "youtube_url": {
                    "type": "string",
                    "description": "HTTPS YouTube video URL (watch, shorts, or youtu.be).",
                },
                "caption": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 2200,
                    "description": "Instagram Reel caption (1..2200 chars).",
                },
                "idempotency_key": {
                    "type": "string",
                    "minLength": 8,
                    "maxLength": 128,
                    "description": "Caller-generated unique key for safe retries.",
                },
                "cover_timestamp_sec": {
                    "type": "number",
                    "minimum": 0,
                    "description": "Optional cover frame timestamp in seconds.",
                },
                "force_repost": {
                    "type": "boolean",
                    "default": False,
                    "description": "If true, bypass duplicate check and force the approval gate.",
                },
            },
            "additionalProperties": False,
        },
        output_schema={
            "type": "object",
            "required": [
                "job_id",
                "status",
                "approval_required",
                "canonical_url",
                "deduplicated",
            ],
            "properties": {
                "job_id": {"type": "string"},
                "status": {"type": "string", "enum": ["queued", "awaiting_approval", "duplicate"]},
                "approval_required": {"type": "boolean"},
                "canonical_url": {"type": "string"},
                "deduplicated": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
        annotations=types.ToolAnnotations(
            title="Submit Reel Job",
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    ),
    types.Tool(
        name="get_job_status",
        title="Get Job Status",
        description=(
            "Fetch the current status, progress, Instagram permalink, and sanitized error "
            "details for a single job by job_id. Does not return local filesystem paths."
        ),
        input_schema={
            "type": "object",
            "required": ["job_id"],
            "properties": {
                "job_id": {
                    "type": "string",
                    "description": "Job ID returned by submit_reel or list_jobs.",
                }
            },
            "additionalProperties": False,
        },
        output_schema=JOB_STATUS_SCHEMA,
        annotations=types.ToolAnnotations(
            title="Get Job Status",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    ),
    types.Tool(
        name="list_jobs",
        title="List Reel Jobs",
        description=(
            "List recent Reel jobs filtered by optional account_id and status, newest first. "
            "Does not return local filesystem paths or media binaries."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "account_id": {
                    "type": "string",
                    "description": "Filter by opaque account_id.",
                },
                "status": {
                    "type": "string",
                    "enum": JOB_STATUS_ENUM,
                    "description": "Filter by job status.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "default": 20,
                    "description": "Maximum number of jobs returned (1..50).",
                },
            },
            "additionalProperties": False,
        },
        output_schema={
            "type": "object",
            "required": ["jobs"],
            "properties": {
                "jobs": {
                    "type": "array",
                    "items": JOB_STATUS_SCHEMA,
                }
            },
            "additionalProperties": False,
        },
        annotations=types.ToolAnnotations(
            title="List Reel Jobs",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    ),
    types.Tool(
        name="cancel_job",
        title="Cancel Reel Job",
        description=(
            "Cancel a job that has not yet entered uploading or a terminal state and remove "
            "its temporary media directory. Jobs already uploading or completed cannot be "
            "cancelled."
        ),
        input_schema={
            "type": "object",
            "required": ["job_id"],
            "properties": {
                "job_id": {"type": "string", "description": "Job ID to cancel."}
            },
            "additionalProperties": False,
        },
        output_schema={
            "type": "object",
            "required": ["job_id", "status", "cancelled"],
            "properties": {
                "job_id": {"type": "string"},
                "status": {"type": "string", "const": "cancelled"},
                "cancelled": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
        annotations=types.ToolAnnotations(
            title="Cancel Reel Job",
            read_only_hint=False,
            destructive_hint=True,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    ),
]


def _ok_result(data: dict[str, Any]) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(data, separators=(",", ":")))],
        structured_content=data,
        is_error=False,
    )


def _error_result(err: SidecarError) -> types.CallToolResult:
    payload = err.to_mcp_error()
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(payload, separators=(",", ":")))],
        is_error=True,
    )


def create_mcp_server(orchestrator: Orchestrator) -> Server:
    """Create the low-level MCP Server with exact contract schemas & annotations."""

    async def handle_list_tools(_ctx: Any, _params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(tools=TOOLS)

    async def handle_call_tool(
        _ctx: Any, params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        name = params.name
        args = dict(params.arguments or {})
        try:
            if name == "list_accounts":
                accounts = [to_mcp_account(a) for a in orchestrator.store.list_accounts()]
                return _ok_result({"accounts": accounts})

            if name == "inspect_video":
                youtube_url = args.get("youtube_url")
                if not isinstance(youtube_url, str):
                    raise SidecarError("INVALID_URL", "youtube_url is required.")
                return _ok_result(await orchestrator.inspect_video(youtube_url))

            if name == "submit_reel":
                cover_ts = args.get("cover_timestamp_sec")
                if cover_ts is not None:
                    cover_ts = float(cover_ts)
                    if cover_ts < 0:
                        raise SidecarError("INVALID_REQUEST", "cover_timestamp_sec must be >= 0.")
                result = await orchestrator.submit_reel(
                    account_id=str(args.get("account_id") or ""),
                    youtube_url=str(args.get("youtube_url") or ""),
                    caption=args.get("caption", ""),
                    idempotency_key=str(args.get("idempotency_key") or ""),
                    cover_timestamp_sec=cover_ts,
                    force_repost=bool(args.get("force_repost", False)),
                )
                return _ok_result(result)

            if name == "get_job_status":
                job_id = str(args.get("job_id") or "")
                job = orchestrator.store.get_job(job_id)
                if job is None:
                    raise SidecarError(
                        "JOB_NOT_FOUND",
                        f"Job '{job_id}' was not found. Use list_jobs to find valid IDs.",
                        http_status=404,
                    )
                return _ok_result(to_mcp_job_status(job))

            if name == "list_jobs":
                account_id = args.get("account_id")
                status = args.get("status")
                raw_limit = args.get("limit", 20)
                limit = max(1, min(50, int(raw_limit)))
                jobs, _total = orchestrator.store.list_jobs(
                    account_id=str(account_id) if account_id else None,
                    status=str(status) if status else None,
                    limit=limit,
                    offset=0,
                )
                return _ok_result({"jobs": [to_mcp_job_status(j) for j in jobs]})

            if name == "cancel_job":
                job_id = str(args.get("job_id") or "")
                await orchestrator.cancel_job(job_id, actor="mcp")
                return _ok_result({"job_id": job_id, "status": "cancelled", "cancelled": True})

            raise SidecarError("UNKNOWN_TOOL", f"Unknown tool: {name}", http_status=404)
        except SidecarError as exc:
            return _error_result(exc)
        except Exception as exc:
            logger.exception("Unexpected MCP tool error for %s", name)
            return _error_result(
                SidecarError(
                    "INTERNAL_ERROR",
                    redact_text(str(exc)) or "Unexpected server error.",
                    http_status=500,
                )
            )

    return Server(
        name="insta-agent",
        version=__version__,
        instructions=SERVER_INSTRUCTIONS,
        on_list_tools=handle_list_tools,
        on_call_tool=handle_call_tool,
    )


class MCPTransportSecurityMiddleware:
    """Enforces exact docs/CONTRACT.md §5 middleware order on every MCP request:

    1. Strict Host validation -> 403
    2. Reject ANY Origin header -> 403
    3. Bearer token constant-time check -> 401 (WWW-Authenticate: Bearer)
    4. MCP-Protocol-Version header check -> 400
    """

    def __init__(self, app: Any, orchestrator: Orchestrator) -> None:
        self.app = app
        self.orchestrator = orchestrator

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive=receive)
        # 1. Host header check
        if not is_valid_host(request.headers.get("host"), self.orchestrator.config.mcp_port):
            resp = JSONResponse(
                {"error": {"code": "FORBIDDEN_HOST", "message": "Invalid Host header."}},
                status_code=403,
            )
            await resp(scope, receive, send)
            return

        # 2. Reject ANY Origin header
        if has_origin_header(request.headers):
            resp = JSONResponse(
                {"error": {"code": "FORBIDDEN_ORIGIN", "message": "Origin header is not allowed."}},
                status_code=403,
            )
            await resp(scope, receive, send)
            return

        # 3. Bearer auth check
        token = extract_bearer_token(request.headers.get("authorization"))
        if not self.orchestrator.verify_mcp_token(token):
            resp = JSONResponse(
                {"error": {"code": "UNAUTHORIZED", "message": "Valid Bearer token required."}},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await resp(scope, receive, send)
            return

        # 4. MCP-Protocol-Version check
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


def create_mcp_asgi_app(orchestrator: Orchestrator) -> Starlette:
    """Create the stateless Streamable HTTP Starlette app mounted at /mcp."""
    mcp_server = create_mcp_server(orchestrator)
    session_manager = StreamableHTTPSessionManager(
        app=mcp_server,
        json_response=True,
        stateless=True,
        # Host/Origin validation is handled strictly by MCPTransportSecurityMiddleware.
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
    return MCPTransportSecurityMiddleware(inner, orchestrator)  # type: ignore[return-value]
