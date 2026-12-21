"""MCP tool dispatch and low-level Server construction."""

from __future__ import annotations

import json
import logging
from typing import Any

import mcp.types as types
from mcp.server.lowlevel import Server

from sidecar import __version__
from sidecar.db.store import to_mcp_account, to_mcp_job_status
from sidecar.interfaces.mcp_schemas import SERVER_INSTRUCTIONS
from sidecar.interfaces.mcp_tool_defs_read import READ_TOOLS
from sidecar.interfaces.mcp_tool_defs_write import WRITE_TOOLS
from sidecar.orchestrator import Orchestrator
from sidecar.security import SidecarError, redact_text

logger = logging.getLogger("sidecar.mcp")

TOOLS: list[types.Tool] = [
    READ_TOOLS[0],
    READ_TOOLS[1],
    WRITE_TOOLS[0],
    READ_TOOLS[2],
    READ_TOOLS[3],
    WRITE_TOOLS[1],
]


def ok_result(data: dict[str, Any]) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(data, separators=(",", ":")))],
        structured_content=data,
        is_error=False,
    )


def error_result(err: SidecarError) -> types.CallToolResult:
    payload = err.to_mcp_error()
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(payload, separators=(",", ":")))],
        is_error=True,
    )


def create_mcp_server(orchestrator: Orchestrator) -> Server:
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
                return ok_result({"accounts": accounts})

            if name == "inspect_video":
                youtube_url = args.get("youtube_url")
                if not isinstance(youtube_url, str):
                    raise SidecarError("INVALID_URL", "youtube_url is required.")
                return ok_result(await orchestrator.inspect_video(youtube_url))

            if name == "submit_reel":
                cover_ts = args.get("cover_timestamp_sec")
                if cover_ts is not None:
                    if isinstance(cover_ts, bool) or not isinstance(cover_ts, (int, float)):
                        raise SidecarError(
                            "INVALID_REQUEST", "cover_timestamp_sec must be a number."
                        )
                    cover_ts = float(cover_ts)
                    if cover_ts < 0:
                        raise SidecarError("INVALID_REQUEST", "cover_timestamp_sec must be >= 0.")
                result = await orchestrator.submit_reel(
                    account_id=str(args.get("account_id") or ""),
                    youtube_url=str(args.get("youtube_url") or ""),
                    caption=args.get("caption", ""),
                    idempotency_key=str(args.get("idempotency_key") or ""),
                    cover_timestamp_sec=cover_ts,
                    clip_start_sec=args.get("clip_start_sec"),
                    clip_end_sec=args.get("clip_end_sec"),
                    reframe_mode=args.get("reframe_mode"),
                    scheduled_for=args.get("scheduled_for"),
                    force_repost=bool(args.get("force_repost", False)),
                )
                return ok_result(result)

            if name == "get_job_status":
                job_id = str(args.get("job_id") or "")
                job = orchestrator.store.get_job(job_id)
                if job is None:
                    raise SidecarError(
                        "JOB_NOT_FOUND",
                        f"Job '{job_id}' was not found. Use list_jobs to find valid IDs.",
                        http_status=404,
                    )
                return ok_result(to_mcp_job_status(job))

            if name == "list_jobs":
                account_id = args.get("account_id")
                status = args.get("status")
                limit = max(1, min(50, int(args.get("limit", 20))))
                jobs, _total = orchestrator.store.list_jobs(
                    account_id=str(account_id) if account_id else None,
                    status=str(status) if status else None,
                    limit=limit,
                    offset=0,
                )
                return ok_result({"jobs": [to_mcp_job_status(j) for j in jobs]})

            if name == "cancel_job":
                job_id = str(args.get("job_id") or "")
                await orchestrator.cancel_job(job_id, actor="mcp")
                return ok_result({"job_id": job_id, "status": "cancelled", "cancelled": True})

            raise SidecarError("UNKNOWN_TOOL", f"Unknown tool: {name}", http_status=404)
        except SidecarError as exc:
            return error_result(exc)
        except Exception as exc:
            logger.exception("Unexpected MCP tool error for %s", name)
            return error_result(
                SidecarError(
                    "INTERNAL_ERROR",
                    redact_text(str(exc)) or "Unexpected server error.",
                    http_status=500,
                )
            )

    return Server(
        name="reelgate",
        version=__version__,
        instructions=SERVER_INSTRUCTIONS,
        on_list_tools=handle_list_tools,
        on_call_tool=handle_call_tool,
    )
