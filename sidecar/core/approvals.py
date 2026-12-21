"""Approval, rejection, and interactive cover frame update workflows."""

from __future__ import annotations

import asyncio
import math
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sidecar.core.config import RuntimeConfig
from sidecar.core.events import EventBus
from sidecar.db.store import JobStore
from sidecar.engine.workspace import ProcessRegistry, WorkspaceManager
from sidecar.security import SidecarError, redact_text, sanitize_caption


@dataclass(frozen=True)
class CoverUpdateDeps:
    config: RuntimeConfig
    store: JobStore
    workspace: WorkspaceManager
    events: EventBus
    process_registry: ProcessRegistry
    cover_locks: dict[str, asyncio.Lock]
    probe_media_fn: Callable[..., Any]
    extract_cover_fn: Callable[..., Any]


async def approve_job_action(
    job_id: str,
    *,
    caption: str | None = None,
    store: JobStore,
    events: EventBus,
    schedule_upload_fn: Callable[[str], None],
) -> dict[str, Any]:
    extra: dict[str, Any] = {"progress_pct": 70, "error_code": None, "error_message": None}
    if caption is not None:
        extra["caption"] = sanitize_caption(caption)
    updated = store.transition_job(
        job_id,
        allowed_from=frozenset({"awaiting_approval"}),
        to_status="queued",
        actor="user",
        event_type="job_approved",
        extra_fields=extra,
        conflict_code="INVALID_STATE",
        conflict_message=f"Job {job_id} is not awaiting approval.",
    )
    events.publish("job:updated", {"job": updated})
    schedule_upload_fn(job_id)
    return updated


async def reject_job_action(
    job_id: str,
    *,
    reason: str | None = None,
    store: JobStore,
    workspace: WorkspaceManager,
    events: EventBus,
    cancelled_jobs: set[str],
) -> dict[str, Any]:
    cancelled_jobs.add(job_id)
    updated = store.transition_job(
        job_id,
        allowed_from=frozenset({"awaiting_approval"}),
        to_status="rejected",
        actor="user",
        event_type="job_rejected",
        extra_fields={
            "error_code": "REJECTED_BY_USER",
            "error_message": redact_text(reason) if reason else "Rejected by user.",
            "local_video_path": None,
            "local_cover_path": None,
        },
        conflict_code="INVALID_STATE",
        conflict_message=f"Job {job_id} is not awaiting approval.",
        audit_details={"reason": redact_text(reason)} if reason else None,
    )
    workspace.cleanup_job_dir(job_id)
    events.publish("job:updated", {"job": updated})
    return updated


def _validate_cover_timestamp(raw: Any) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise SidecarError(
            "INVALID_REQUEST",
            "timestamp_sec must be a finite non-negative number.",
            http_status=400,
        )
    ts = float(raw)
    if not math.isfinite(ts) or ts < 0.0:
        raise SidecarError(
            "INVALID_REQUEST",
            "timestamp_sec must be a finite non-negative number.",
            http_status=400,
        )
    return ts


def _commit_cover_update(
    deps: CoverUpdateDeps,
    *,
    job_id: str,
    tmp_cover_path: Path,
    cover_path: Path,
    effective_ts: float,
) -> dict[str, Any]:
    latest = deps.store.get_job(job_id)
    if latest is None or latest["status"] != "awaiting_approval":
        raise SidecarError(
            "INVALID_STATE",
            f"Job {job_id} is not awaiting approval.",
            http_status=409,
        )
    os.replace(tmp_cover_path, cover_path)
    updated = deps.store.update_job(
        job_id,
        cover_timestamp_sec=effective_ts,
        local_cover_path=str(cover_path),
    )
    if updated is None:
        raise SidecarError("JOB_NOT_FOUND", f"Job {job_id} not found.", http_status=404)
    deps.store.append_audit(
        actor="user",
        event_type="job_cover_updated",
        account_id=updated["account_id"],
        job_id=job_id,
        details={"cover_timestamp_sec": effective_ts},
    )
    return updated


async def update_job_cover(
    job_id: str,
    timestamp_sec: Any,
    deps: CoverUpdateDeps,
) -> dict[str, Any]:
    requested_ts = _validate_cover_timestamp(timestamp_sec)
    lock = deps.cover_locks.setdefault(job_id, asyncio.Lock())
    async with lock:
        job = deps.store.get_job(job_id)
        if job is None:
            raise SidecarError("JOB_NOT_FOUND", f"Job {job_id} not found.", http_status=404)
        if job["status"] != "awaiting_approval":
            raise SidecarError(
                "INVALID_STATE",
                f"Job {job_id} is not awaiting approval.",
                http_status=409,
            )

        raw_video_path = job.get("local_video_path")
        if not isinstance(raw_video_path, str) or not raw_video_path:
            raise SidecarError(
                "MEDIA_UNSUPPORTED",
                "Prepared video file is unavailable for cover extraction.",
                http_status=409,
            )
        video_path = deps.workspace.assert_within_root(Path(raw_video_path))
        video_exists = await asyncio.to_thread(video_path.is_file)
        if not video_exists:
            raise SidecarError(
                "MEDIA_UNSUPPORTED",
                "Prepared video file is unavailable for cover extraction.",
                http_status=409,
            )

        job_dir = deps.workspace.job_dir(job_id)
        cover_path = deps.workspace.assert_within_root(job_dir / "cover.jpg")
        tmp_cover_path = deps.workspace.assert_within_root(job_dir / "cover.tmp.jpg")

        probe = await deps.probe_media_fn(video_path, deps.config.ffprobe_path)
        duration_sec = float(probe.duration_sec or 0.0)
        effective_ts = requested_ts
        if duration_sec > 0.2:
            effective_ts = round(min(requested_ts, duration_sec - 0.1), 3)

        await asyncio.to_thread(tmp_cover_path.unlink, missing_ok=True)
        try:
            await deps.extract_cover_fn(
                video_path,
                tmp_cover_path,
                deps.config.ffmpeg_path,
                timestamp_sec=effective_ts,
                duration_sec=duration_sec,
                process_registry=deps.process_registry,
                job_id=job_id,
            )
            tmp_size = await asyncio.to_thread(
                lambda: tmp_cover_path.stat().st_size if tmp_cover_path.is_file() else 0
            )
            if tmp_size <= 0:
                raise SidecarError(
                    "MEDIA_UNSUPPORTED",
                    "Failed to extract a non-empty cover frame.",
                )
            updated = _commit_cover_update(
                deps,
                job_id=job_id,
                tmp_cover_path=tmp_cover_path,
                cover_path=cover_path,
                effective_ts=effective_ts,
            )
        except Exception:
            await asyncio.to_thread(tmp_cover_path.unlink, missing_ok=True)
            raise

        deps.events.publish("job:updated", {"job": updated})
        return updated
