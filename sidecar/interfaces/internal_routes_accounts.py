"""Account management, login test, and challenge resolution routes for Internal API."""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from sidecar.interfaces.internal_common import bad_json_response, error_response, read_json_body
from sidecar.orchestrator import Orchestrator
from sidecar.security import SidecarError


def build_account_routes(orchestrator: Orchestrator) -> list[Route]:
    async def list_accounts(_request: Request) -> JSONResponse:
        return JSONResponse({"accounts": orchestrator.store.list_accounts()})

    async def create_account(request: Request) -> JSONResponse:
        try:
            body = await read_json_body(request)
        except Exception:
            return bad_json_response()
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
            return error_response(exc)
        except (TypeError, ValueError) as exc:
            return error_response(SidecarError("INVALID_REQUEST", str(exc)))

    async def patch_account(request: Request) -> JSONResponse:
        account_id = request.path_params["account_id"]
        try:
            body = await read_json_body(request)
        except Exception:
            return bad_json_response()
        try:
            account = orchestrator.store.update_account(account_id, **body)
            if account is None:
                return error_response(
                    SidecarError(
                        "ACCOUNT_NOT_FOUND", f"Account {account_id} not found.", http_status=404
                    )
                )
            return JSONResponse({"account": account})
        except SidecarError as exc:
            return error_response(exc)

    async def delete_account(request: Request) -> JSONResponse:
        account_id = request.path_params["account_id"]
        existed, cancelled_ids = orchestrator.store.delete_account(account_id)
        if not existed:
            return error_response(
                SidecarError(
                    "ACCOUNT_NOT_FOUND", f"Account {account_id} not found.", http_status=404
                )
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
            return error_response(exc)

    async def submit_challenge(request: Request) -> JSONResponse:
        account_id = request.path_params["account_id"]
        try:
            body = await read_json_body(request, allow_empty=True)
        except Exception:
            return bad_json_response()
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
            return error_response(exc)

    return [
        Route("/internal/accounts", list_accounts, methods=["GET"]),
        Route("/internal/accounts", create_account, methods=["POST"]),
        Route("/internal/accounts/{account_id}", patch_account, methods=["PATCH"]),
        Route("/internal/accounts/{account_id}", delete_account, methods=["DELETE"]),
        Route("/internal/accounts/{account_id}/test-login", test_login, methods=["POST"]),
        Route("/internal/accounts/{account_id}/challenge", submit_challenge, methods=["POST"]),
    ]
