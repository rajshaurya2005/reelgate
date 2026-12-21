"""Internal Control API (127.0.0.1:<internal_port>) matching docs/CONTRACT.md §3."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

from sidecar import __version__
from sidecar.orchestrator import Orchestrator
from sidecar.security import SidecarError, constant_time_equals, redact_text

logger = logging.getLogger("sidecar.internal_api")


def _err(exc: SidecarError) -> JSONResponse:
    return JSONResponse(exc.to_internal_error(), status_code=exc.http_status)


def _bad_json() -> JSONResponse:
    return JSONResponse(
        {"error": {"code": "INVALID_JSON", "message": "Request body must be valid JSON.", "details": {}}},
        status_code=400,
    )


async def _read_json(request: Request, *, allow_empty: bool = False) -> dict[str, Any]:
    raw = await request.body()
    if not raw.strip():
        return {} if allow_empty else (_ for _ in ()).throw(ValueError("empty"))
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("JSON body must be an object")
    return data


class InternalSecretMiddleware:
    """Enforce X-Internal-Secret constant-time verification on every /internal/* route."""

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


def create_internal_app(
    orchestrator: Orchestrator,
    *,
    on_shutdown_request: Callable[[], None] | None = None,
) -> Any:
    """Build the Internal Control API Starlette application."""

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
            body = await _read_json(request)
        except Exception:
            return _bad_json()
        token = body.get("mcp_token")
        if not isinstance(token, str) or not token.strip():
            return _err(SidecarError("INVALID_REQUEST", "mcp_token must be a non-empty string."))
        orchestrator.set_mcp_token(token.strip())
        return JSONResponse({"ok": True})

    async def list_accounts(_request: Request) -> JSONResponse:
        return JSONResponse({"accounts": orchestrator.store.list_accounts()})

    async def create_account(request: Request) -> JSONResponse:
        try:
            body = await _read_json(request)
        except Exception:
            return _bad_json()
        try:
            account_id = str(body.get("account_id") or "")
            label = str(body.get("label") or "")
            handle = str(body.get("handle") or "")
            if not account_id or not label or not handle:
                raise SidecarError("INVALID_REQUEST", "account_id, label, and handle are required.")
            account = orchestrator.store.create_account(
                account_id=account_id,
                label=label,
                handle=handle,
                posting_mode=str(body.get("posting_mode") or "approval_required"),
                cooldown_minutes=int(body.get("cooldown_minutes", 15)),
                daily_cap=int(body.get("daily_cap", 5)),
                style_hint=body.get("style_hint"),
            )
            return JSONResponse({"account": account}, status_code=201)
        except SidecarError as exc:
            return _err(exc)
        except (TypeError, ValueError) as exc:
            return _err(SidecarError("INVALID_REQUEST", str(exc)))

    async def patch_account(request: Request) -> JSONResponse:
        account_id = request.path_params["account_id"]
        try:
            body = await _read_json(request)
        except Exception:
            return _bad_json()
        try:
            account = orchestrator.store.update_account(account_id, **body)
            if account is None:
                return _err(
                    SidecarError("ACCOUNT_NOT_FOUND", f"Account {account_id} not found.", http_status=404)
                )
            return JSONResponse({"account": account})
        except SidecarError as exc:
            return _err(exc)

    async def delete_account(request: Request) -> JSONResponse:
        account_id = request.path_params["account_id"]
        existed, cancelled_ids = orchestrator.store.delete_account(account_id)
        if not existed:
            return _err(
                SidecarError("ACCOUNT_NOT_FOUND", f"Account {account_id} not found.", http_status=404)
            )
        for job_id in cancelled_ids:
            orchestrator.process_registry.kill_job(job_id)
            orchestrator.workspace.cleanup_job_dir(job_id)
        return JSONResponse(
            {"ok": True, "account_id": account_id, "cancelled_jobs": len(cancelled_ids)}
        )

    async def test_login(request: Request) -> JSONResponse:
        account_id = request.path_params["account_id"]
        try:
            res = await orchestrator.test_login(account_id)
            return JSONResponse(
                {
                    "ok": res.ok,
                    "status": res.status,
                    "handle": res.handle,
                    "challenge": res.challenge.to_event_payload() if res.challenge else None,
                    "error": res.error,
                }
            )
        except SidecarError as exc:
            return _err(exc)

    async def submit_challenge(request: Request) -> JSONResponse:
        account_id = request.path_params["account_id"]
        try:
            body = await _read_json(request, allow_empty=True)
        except Exception:
            return _bad_json()
        try:
            res = await orchestrator.resolve_challenge(
                account_id,
                code=body.get("code"),
                action=body.get("action"),
            )
            return JSONResponse(
                {
                    "ok": res.ok,
                    "status": res.status,
                    "message": res.error or (res.challenge.message if res.challenge else None),
                }
            )
        except SidecarError as exc:
            return _err(exc)

    async def list_jobs(request: Request) -> JSONResponse:
        qp = request.query_params
        try:
            limit = int(qp.get("limit", "50"))
            offset = int(qp.get("offset", "0"))
            jobs, total = orchestrator.store.list_jobs(
                account_id=qp.get("account_id") or None,
                status=qp.get("status") or None,
                limit=limit,
                offset=offset,
            )
            return JSONResponse({"jobs": jobs, "total": total})
        except SidecarError as exc:
            return _err(exc)
        except ValueError:
            return _err(SidecarError("INVALID_REQUEST", "limit and offset must be integers."))

    async def get_job(request: Request) -> JSONResponse:
        job_id = request.path_params["job_id"]
        job = orchestrator.store.get_job(job_id)
        if job is None:
            return _err(SidecarError("JOB_NOT_FOUND", f"Job {job_id} not found.", http_status=404))
        return JSONResponse({"job": job})

    async def approve_job(request: Request) -> JSONResponse:
        job_id = request.path_params["job_id"]
        try:
            body = await _read_json(request, allow_empty=True)
        except Exception:
            return _bad_json()
        try:
            job = await orchestrator.approve_job(job_id, caption=body.get("caption"))
            return JSONResponse({"job": job})
        except SidecarError as exc:
            return _err(exc)

    async def reject_job(request: Request) -> JSONResponse:
        job_id = request.path_params["job_id"]
        try:
            body = await _read_json(request, allow_empty=True)
        except Exception:
            return _bad_json()
        try:
            job = await orchestrator.reject_job(job_id, reason=body.get("reason"))
            return JSONResponse({"job": job})
        except SidecarError as exc:
            return _err(exc)

    async def cancel_job(request: Request) -> JSONResponse:
        job_id = request.path_params["job_id"]
        try:
            job = await orchestrator.cancel_job(job_id, actor="user")
            return JSONResponse({"job": job})
        except SidecarError as exc:
            return _err(exc)

    async def update_binaries(request: Request) -> JSONResponse:
        try:
            body = await _read_json(request)
        except Exception:
            return _bad_json()
        ytdlp_path = body.get("ytdlp_path")
        if not isinstance(ytdlp_path, str) or not ytdlp_path.strip():
            return _err(SidecarError("INVALID_REQUEST", "ytdlp_path is required."))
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
            return _err(exc)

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

    routes = [
        Route("/internal/health", health, methods=["GET"]),
        Route("/internal/shutdown", shutdown, methods=["POST"]),
        Route("/internal/token", rotate_token, methods=["POST"]),
        Route("/internal/accounts", list_accounts, methods=["GET"]),
        Route("/internal/accounts", create_account, methods=["POST"]),
        Route("/internal/accounts/{account_id}", patch_account, methods=["PATCH"]),
        Route("/internal/accounts/{account_id}", delete_account, methods=["DELETE"]),
        Route("/internal/accounts/{account_id}/test-login", test_login, methods=["POST"]),
        Route("/internal/accounts/{account_id}/challenge", submit_challenge, methods=["POST"]),
        Route("/internal/jobs", list_jobs, methods=["GET"]),
        Route("/internal/jobs/{job_id}", get_job, methods=["GET"]),
        Route("/internal/jobs/{job_id}/approve", approve_job, methods=["POST"]),
        Route("/internal/jobs/{job_id}/reject", reject_job, methods=["POST"]),
        Route("/internal/jobs/{job_id}/cancel", cancel_job, methods=["POST"]),
        Route("/internal/events", events, methods=["GET"]),
        Route("/internal/binaries", update_binaries, methods=["POST"]),
    ]

    async def handle_exception(_request: Request, exc: Exception) -> JSONResponse:
        if isinstance(exc, SidecarError):
            return _err(exc)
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
