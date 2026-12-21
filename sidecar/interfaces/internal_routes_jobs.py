"""Job listing, inspection, approval, rejection, and cancellation routes for Internal API."""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from sidecar.interfaces.internal_common import bad_json_response, error_response, read_json_body
from sidecar.orchestrator import Orchestrator
from sidecar.security import SidecarError


def build_job_routes(orchestrator: Orchestrator) -> list[Route]:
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
            return error_response(exc)
        except ValueError:
            return error_response(
                SidecarError("INVALID_REQUEST", "limit and offset must be integers.")
            )

    async def get_job(request: Request) -> JSONResponse:
        job_id = request.path_params["job_id"]
        job = orchestrator.store.get_job(job_id)
        if job is None:
            return error_response(
                SidecarError("JOB_NOT_FOUND", f"Job {job_id} not found.", http_status=404)
            )
        return JSONResponse({"job": job})

    async def approve_job(request: Request) -> JSONResponse:
        job_id = request.path_params["job_id"]
        try:
            body = await read_json_body(request, allow_empty=True)
        except Exception:
            return bad_json_response()
        try:
            job = await orchestrator.approve_job(
                job_id,
                caption=body.get("caption"),
                scheduled_for=body.get("scheduled_for"),
            )
            return JSONResponse({"job": job})
        except SidecarError as exc:
            return error_response(exc)

    async def reject_job(request: Request) -> JSONResponse:
        job_id = request.path_params["job_id"]
        try:
            body = await read_json_body(request, allow_empty=True)
        except Exception:
            return bad_json_response()
        try:
            job = await orchestrator.reject_job(job_id, reason=body.get("reason"))
            return JSONResponse({"job": job})
        except SidecarError as exc:
            return error_response(exc)

    async def update_job_cover(request: Request) -> JSONResponse:
        job_id = request.path_params["job_id"]
        try:
            body = await read_json_body(request, allow_empty=False)
        except Exception:
            return bad_json_response()
        try:
            job = await orchestrator.update_job_cover(job_id, body.get("timestamp_sec"))
            return JSONResponse({"job": job})
        except SidecarError as exc:
            return error_response(exc)

    async def cancel_job(request: Request) -> JSONResponse:
        job_id = request.path_params["job_id"]
        try:
            job = await orchestrator.cancel_job(job_id, actor="user")
            return JSONResponse({"job": job})
        except SidecarError as exc:
            return error_response(exc)

    return [
        Route("/internal/jobs", list_jobs, methods=["GET"]),
        Route("/internal/jobs/{job_id}", get_job, methods=["GET"]),
        Route("/internal/jobs/{job_id}/approve", approve_job, methods=["POST"]),
        Route("/internal/jobs/{job_id}/cover", update_job_cover, methods=["POST"]),
        Route("/internal/jobs/{job_id}/reject", reject_job, methods=["POST"]),
        Route("/internal/jobs/{job_id}/cancel", cancel_job, methods=["POST"]),
    ]
