"""Graceful shutdown and binary validation helpers."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sidecar.core.events import EventBus
from sidecar.db.store import JobStore
from sidecar.engine.workspace import ProcessRegistry, WorkspaceManager
from sidecar.security import SidecarError


async def validate_ytdlp_binary(
    new_path: str,
    *,
    get_binary_version_fn: Callable[..., Any],
) -> tuple[str, str]:
    p = Path(new_path)
    exists = await asyncio.to_thread(p.exists)
    if not p.is_absolute() or not exists:
        raise SidecarError("INVALID_REQUEST", f"Invalid yt-dlp binary path: {new_path}")
    version = await get_binary_version_fn(str(p), "--version")
    if not version:
        raise SidecarError("INVALID_REQUEST", "Failed to execute yt-dlp --version.")
    return str(p), version


async def drain_and_shutdown(
    *,
    store: JobStore,
    workspace: WorkspaceManager,
    events: EventBus,
    process_registry: ProcessRegistry,
    cancelled_jobs: set[str],
    tasks: dict[str, asyncio.Task[None]],
    drain_timeout_sec: float = 5.0,
) -> int:
    in_flight = store.list_in_flight_jobs()
    drained = 0
    for job in in_flight:
        if job["status"] in {"downloading", "transcoding"}:
            cancelled_jobs.add(job["job_id"])
            process_registry.kill_job(job["job_id"])
            updated = store.update_job(
                job["job_id"],
                status="failed",
                error_code="INTERRUPTED_BY_RESTART",
                error_message="Sidecar shut down while processing this job.",
                local_video_path=None,
                local_cover_path=None,
            )
            if updated:
                events.publish("job:updated", {"job": updated})
            workspace.cleanup_job_dir(job["job_id"])
            drained += 1
    pending_tasks = [t for t in tasks.values() if not t.done()]
    if pending_tasks:
        done, still_pending = await asyncio.wait(pending_tasks, timeout=drain_timeout_sec)
        drained += len(done)
        for t in still_pending:
            t.cancel()
    process_registry.kill_all()
    return drained
