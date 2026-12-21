"""System, lifecycle, token rotation, binary update, and SSE routes for Internal API."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable

from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

from sidecar import __version__
from sidecar.interfaces.internal_common import bad_json_response, error_response, read_json_body
from sidecar.orchestrator import Orchestrator
from sidecar.security import SidecarError


def build_system_routes(
    orchestrator: Orchestrator,
    *,
    on_shutdown_request: Callable[[], None] | None = None,
) -> list[Route]:
    async def health(_request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "status": "ok",
                "version": __version__,
                "mcp_port": orchestrator.config.mcp_port,
                "uptime_sec": orchestrator.uptime_sec,
                "ytdlp_version": orchestrator.ytdlp_version,
                "ffmpeg_version": orchestrator.ffmpeg_version,
                "active_jobs": orchestrator.store.count_active_jobs(),
            }
        )

    async def shutdown(_request: Request) -> JSONResponse:
        drained = await orchestrator.shutdown()
        if on_shutdown_request is not None:
            on_shutdown_request()
        return JSONResponse({"status": "shutting_down", "drained_jobs": drained})

    async def rotate_token(request: Request) -> JSONResponse:
        try:
            body = await read_json_body(request)
        except Exception:
            return bad_json_response()
        token = body.get("mcp_token")
        if not isinstance(token, str) or not token.strip():
            return error_response(
                SidecarError("INVALID_REQUEST", "mcp_token must be a non-empty string.")
            )
        orchestrator.set_mcp_token(token.strip())
        return JSONResponse({"ok": True})

    async def update_binaries(request: Request) -> JSONResponse:
        try:
            body = await read_json_body(request)
        except Exception:
            return bad_json_response()
        ytdlp_path = body.get("ytdlp_path")
        if not isinstance(ytdlp_path, str) or not ytdlp_path.strip():
            return error_response(SidecarError("INVALID_REQUEST", "ytdlp_path is required."))
        try:
            version = await orchestrator.update_ytdlp_binary(ytdlp_path.strip())
            return JSONResponse(
                {
                    "ok": True,
                    "ytdlp_path": orchestrator.config.ytdlp_path,
                    "ytdlp_version": version,
                }
            )
        except SidecarError as exc:
            return error_response(exc)

    async def events(request: Request) -> StreamingResponse:
        queue = orchestrator.events.subscribe()

        async def generator():
            try:
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        event_name, payload = await asyncio.wait_for(queue.get(), timeout=15.0)
                        data = json.dumps(payload, separators=(",", ":"))
                        yield f"event: {event_name}\ndata: {data}\n\n"
                    except TimeoutError:
                        yield ": ping\n\n"
            finally:
                orchestrator.events.unsubscribe(queue)

        return StreamingResponse(
            generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return [
        Route("/internal/health", health, methods=["GET"]),
        Route("/internal/shutdown", shutdown, methods=["POST"]),
        Route("/internal/token", rotate_token, methods=["POST"]),
        Route("/internal/events", events, methods=["GET"]),
        Route("/internal/binaries", update_binaries, methods=["POST"]),
    ]
