"""Media download, transcoding, and cover extraction pipeline step."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sidecar.core.config import RuntimeConfig
from sidecar.core.events import EventBus
from sidecar.core.scheduler import is_future_iso
from sidecar.db.store import JobStore
from sidecar.engine.media import compute_clip_download_window
from sidecar.engine.workspace import ProcessRegistry, WorkspaceManager
from sidecar.security import SidecarError, redact_text

logger = logging.getLogger("sidecar.orchestrator")


@dataclass(frozen=True)
class MediaPipelineDeps:
    config: RuntimeConfig
    store: JobStore
    workspace: WorkspaceManager
    events: EventBus
    process_registry: ProcessRegistry
    media_sem: asyncio.Semaphore
    cancelled_jobs: set[str]
    download_video_fn: Callable[..., Any]
    prepare_reel_media_fn: Callable[..., Any]
    extract_cover_fn: Callable[..., Any]
    schedule_upload_fn: Callable[[str], None]


async def run_media_pipeline(job_id: str, deps: MediaPipelineDeps) -> None:
    job = deps.store.get_job(job_id)
    if job is None or job_id in deps.cancelled_jobs or job["status"] != "queued":
        return

    keep_workspace = False
    job_dir: Path | None = None
    try:
        async with deps.media_sem:
            if job_id in deps.cancelled_jobs:
                return
            current = deps.store.get_job(job_id)
            if current is None or current["status"] != "queued":
                return

            job_dir = deps.workspace.create_job_dir(job_id)
            updated = deps.store.update_job(job_id, status="downloading", progress_pct=10)
            if updated:
                deps.events.publish("job:updated", {"job": updated})

            clip_start_sec = current.get("clip_start_sec")
            clip_end_sec = current.get("clip_end_sec")
            download_offset_sec = (
                compute_clip_download_window(clip_start_sec, clip_end_sec)[2]
                if clip_start_sec is not None and clip_end_sec is not None
                else 0.0
            )
            source_path = await deps.download_video_fn(
                current["canonical_url"],
                job_dir,
                deps.config.ytdlp_path,
                clip_start_sec=clip_start_sec,
                clip_end_sec=clip_end_sec,
                process_registry=deps.process_registry,
                job_id=job_id,
            )
            if job_id in deps.cancelled_jobs:
                return

            updated = deps.store.update_job(job_id, status="transcoding", progress_pct=35)
            if updated:
                deps.events.publish("job:updated", {"job": updated})

            reel_path, probe = await deps.prepare_reel_media_fn(
                source_path,
                job_dir,
                deps.config.ffmpeg_path,
                deps.config.ffprobe_path,
                clip_start_sec=clip_start_sec,
                clip_end_sec=clip_end_sec,
                download_offset_sec=download_offset_sec,
                reframe_mode=current.get("reframe_mode") or "original",
                process_registry=deps.process_registry,
                job_id=job_id,
            )
            if job_id in deps.cancelled_jobs:
                return

            cover_path = job_dir / "cover.jpg"
            await deps.extract_cover_fn(
                reel_path,
                cover_path,
                deps.config.ffmpeg_path,
                timestamp_sec=current.get("cover_timestamp_sec"),
                duration_sec=probe.duration_sec,
                process_registry=deps.process_registry,
                job_id=job_id,
            )
            cover_str = str(cover_path) if cover_path.exists() else None

            if current["approval_required"]:
                keep_workspace = True
                updated = deps.store.update_job(
                    job_id,
                    status="awaiting_approval",
                    progress_pct=60,
                    warnings=probe.warnings,
                    local_video_path=str(reel_path),
                    local_cover_path=cover_str,
                )
                if updated:
                    deps.events.publish("job:updated", {"job": updated})
                    deps.events.publish(
                        "approval:created",
                        {
                            "job_id": updated["job_id"],
                            "account_id": updated["account_id"],
                            "canonical_url": updated["canonical_url"],
                            "title": updated.get("title") or updated["video_id"],
                            "caption": updated["caption"],
                            "local_video_path": str(reel_path),
                            "local_cover_path": cover_str,
                            "warnings": updated["warnings"],
                            "created_at": updated["created_at"],
                        },
                    )
                return

            if is_future_iso(current.get("scheduled_for")):
                keep_workspace = True
                updated = deps.store.update_job(
                    job_id,
                    status="scheduled",
                    progress_pct=70,
                    warnings=probe.warnings,
                    local_video_path=str(reel_path),
                    local_cover_path=cover_str,
                )
                if updated:
                    deps.events.publish("job:updated", {"job": updated})
                return

            keep_workspace = True
            updated = deps.store.update_job(
                job_id,
                progress_pct=65,
                warnings=probe.warnings,
                local_video_path=str(reel_path),
                local_cover_path=cover_str,
            )
            if updated:
                deps.events.publish("job:updated", {"job": updated})
            deps.schedule_upload_fn(job_id)

    except asyncio.CancelledError:
        keep_workspace = False
        raise
    except SidecarError as exc:
        if job_id in deps.cancelled_jobs:
            return
        failed = deps.store.update_job(
            job_id,
            status="failed",
            error_code=exc.code,
            error_message=exc.message,
            local_video_path=None,
            local_cover_path=None,
        )
        if failed:
            deps.events.publish("job:updated", {"job": failed})
    except Exception as exc:
        if job_id in deps.cancelled_jobs:
            return
        logger.exception("Unhandled media pipeline error for %s", job_id)
        failed = deps.store.update_job(
            job_id,
            status="failed",
            error_code="MEDIA_UNSUPPORTED",
            error_message=redact_text(str(exc)) or "Unexpected media processing error.",
            local_video_path=None,
            local_cover_path=None,
        )
        if failed:
            deps.events.publish("job:updated", {"job": failed})
    finally:
        if not keep_workspace and job_dir is not None:
            deps.workspace.cleanup_job_dir(job_id)
