"""Job orchestrator facade coordinating locks, pipelines, approvals, challenges, and SSE."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from sidecar.core.challenges import resolve_account_challenge, test_account_login
from sidecar.core.config import RuntimeConfig
from sidecar.core.events import EventBus, SSELogHandler
from sidecar.core.lifecycle import drain_and_shutdown
from sidecar.core.media_pipeline import MediaPipelineDeps, run_media_pipeline
from sidecar.core.submission import inspect_video_for_mcp, submit_reel_job
from sidecar.core.upload_pipeline import UploadPipelineDeps, run_upload_job
from sidecar.db.store import NON_CANCELLABLE_STATUSES, JobStore
from sidecar.engine.instagram import ChallengeInfo, InstagramEngine, LoginResult
from sidecar.engine.media import (
    download_video,
    extract_cover,
    get_binary_version,
    inspect_video_metadata,
    prepare_reel_media,
)
from sidecar.engine.workspace import ProcessRegistry, WorkspaceManager
from sidecar.security import (
    SECRET_REGISTRY,
    SidecarError,
    constant_time_equals,
    redact_text,
    sanitize_caption,
)


class Orchestrator:
    def __init__(
        self,
        config: RuntimeConfig,
        store: JobStore,
        workspace: WorkspaceManager,
        ig_engine: InstagramEngine,
        *,
        max_concurrent_media: int = 2,
    ) -> None:
        self.config = config
        self.store = store
        self.workspace = workspace
        self.ig_engine = ig_engine
        self.events = EventBus()
        self.process_registry = ProcessRegistry()

        self._media_sem = asyncio.Semaphore(max_concurrent_media)
        self._account_locks: dict[str, asyncio.Lock] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._cancelled_jobs: set[str] = set()
        self._pending_challenges: dict[str, ChallengeInfo] = {}
        self._jobs_waiting_challenge: dict[str, set[str]] = {}
        self._accepting_mcp = True
        self._shutting_down = False
        self._mcp_token: str | None = None
        self._started_at: float = 0.0
        self.ytdlp_version: str | None = None
        self.ffmpeg_version: str | None = None

    def set_mcp_token(self, token: str) -> None:
        if self._mcp_token:
            SECRET_REGISTRY.unregister(self._mcp_token)
        SECRET_REGISTRY.register(token)
        self._mcp_token = token

    def verify_mcp_token(self, candidate: str | None) -> bool:
        return constant_time_equals(candidate, self._mcp_token)

    def _get_account_lock(self, account_id: str) -> asyncio.Lock:
        lock = self._account_locks.get(account_id)
        if lock is None:
            lock = asyncio.Lock()
            self._account_locks[account_id] = lock
        return lock

    async def startup(self) -> None:
        self._started_at = time.monotonic()
        for job in self.store.reconcile_interrupted_jobs():
            self.events.publish("job:updated", {"job": job})
        self.workspace.sweep_orphans(self.store.list_active_job_ids())
        self.ytdlp_version = await get_binary_version(self.config.ytdlp_path, "--version")
        self.ffmpeg_version = await get_binary_version(self.config.ffmpeg_path, "-version")

    @property
    def uptime_sec(self) -> float:
        return max(0.0, round(time.monotonic() - self._started_at, 1)) if self._started_at else 0.0

    @property
    def accepting_mcp(self) -> bool:
        return self._accepting_mcp

    async def inspect_video(self, youtube_url: str) -> dict[str, Any]:
        return await inspect_video_for_mcp(
            youtube_url,
            ytdlp_path=self.config.ytdlp_path,
            store=self.store,
            inspect_metadata_fn=inspect_video_metadata,
        )

    async def submit_reel(
        self,
        *,
        account_id: str,
        youtube_url: str,
        caption: str,
        idempotency_key: str,
        cover_timestamp_sec: float | None = None,
        clip_start_sec: Any = None,
        clip_end_sec: Any = None,
        reframe_mode: Any = None,
        force_repost: bool = False,
    ) -> dict[str, Any]:
        return await submit_reel_job(
            accepting_mcp=self._accepting_mcp,
            account_id=account_id,
            youtube_url=youtube_url,
            caption=caption,
            idempotency_key=idempotency_key,
            cover_timestamp_sec=cover_timestamp_sec,
            clip_start_sec=clip_start_sec,
            clip_end_sec=clip_end_sec,
            reframe_mode=reframe_mode,
            force_repost=force_repost,
            store=self.store,
            events=self.events,
            schedule_media_fn=self._schedule_media_job,
        )

    def _schedule_media_job(self, job_id: str) -> None:
        task = asyncio.create_task(self._run_media_pipeline(job_id), name=f"media:{job_id}")
        self._tasks[job_id] = task
        task.add_done_callback(lambda _t: self._tasks.pop(job_id, None))

    def _schedule_upload_job(self, job_id: str) -> None:
        task = asyncio.create_task(self._run_upload(job_id), name=f"upload:{job_id}")
        self._tasks[job_id] = task
        task.add_done_callback(lambda _t: self._tasks.pop(job_id, None))

    async def _run_media_pipeline(self, job_id: str) -> None:
        await run_media_pipeline(
            job_id,
            MediaPipelineDeps(
                config=self.config,
                store=self.store,
                workspace=self.workspace,
                events=self.events,
                process_registry=self.process_registry,
                media_sem=self._media_sem,
                cancelled_jobs=self._cancelled_jobs,
                download_video_fn=download_video,
                prepare_reel_media_fn=prepare_reel_media,
                extract_cover_fn=extract_cover,
                schedule_upload_fn=self._schedule_upload_job,
            ),
        )

    async def _run_upload(self, job_id: str) -> None:
        await run_upload_job(
            job_id,
            UploadPipelineDeps(
                store=self.store,
                workspace=self.workspace,
                ig_engine=self.ig_engine,
                events=self.events,
                cancelled_jobs=self._cancelled_jobs,
                pending_challenges=self._pending_challenges,
                jobs_waiting_challenge=self._jobs_waiting_challenge,
                get_account_lock=self._get_account_lock,
            ),
        )

    async def approve_job(self, job_id: str, caption: str | None = None) -> dict[str, Any]:
        extra: dict[str, Any] = {"progress_pct": 70, "error_code": None, "error_message": None}
        if caption is not None:
            extra["caption"] = sanitize_caption(caption)
        updated = self.store.transition_job(
            job_id,
            allowed_from=frozenset({"awaiting_approval"}),
            to_status="queued",
            actor="user",
            event_type="job_approved",
            extra_fields=extra,
            conflict_code="INVALID_STATE",
            conflict_message=f"Job {job_id} is not awaiting approval.",
        )
        self.events.publish("job:updated", {"job": updated})
        self._schedule_upload_job(job_id)
        return updated

    async def reject_job(self, job_id: str, reason: str | None = None) -> dict[str, Any]:
        self._cancelled_jobs.add(job_id)
        updated = self.store.transition_job(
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
        self.workspace.cleanup_job_dir(job_id)
        self.events.publish("job:updated", {"job": updated})
        return updated

    async def cancel_job(self, job_id: str, *, actor: str = "mcp") -> dict[str, Any]:
        allowed_from = frozenset({"queued", "downloading", "transcoding", "awaiting_approval"})
        updated = self.store.transition_job(
            job_id,
            allowed_from=allowed_from,
            to_status="cancelled",
            actor=actor,
            event_type="job_cancelled",
            extra_fields={"local_video_path": None, "local_cover_path": None},
            conflict_code="JOB_NOT_CANCELLABLE",
            conflict_message=(
                f"Job {job_id} cannot be cancelled because it is uploading or already finished."
            ),
        )
        self._cancelled_jobs.add(job_id)
        self.process_registry.kill_job(job_id)
        task = self._tasks.pop(job_id, None)
        if task is not None and not task.done():
            task.cancel()
        self.workspace.cleanup_job_dir(job_id)
        for jobs in self._jobs_waiting_challenge.values():
            jobs.discard(job_id)
        if updated["status"] not in NON_CANCELLABLE_STATUSES:
            updated = self.store.get_job(job_id) or updated
        self.events.publish("job:updated", {"job": updated})
        return updated

    async def test_login(self, account_id: str) -> LoginResult:
        return await test_account_login(
            account_id,
            store=self.store,
            ig_engine=self.ig_engine,
            events=self.events,
            pending_challenges=self._pending_challenges,
        )

    async def resolve_challenge(
        self, account_id: str, *, code: str | None = None, action: str | None = None
    ) -> LoginResult:
        return await resolve_account_challenge(
            account_id,
            code=code,
            action=action,
            store=self.store,
            ig_engine=self.ig_engine,
            events=self.events,
            pending_challenges=self._pending_challenges,
            jobs_waiting_challenge=self._jobs_waiting_challenge,
            schedule_upload_fn=self._schedule_upload_job,
        )

    async def update_ytdlp_binary(self, new_path: str) -> str:
        p = Path(new_path)
        exists = await asyncio.to_thread(p.exists)
        if not p.is_absolute() or not exists:
            raise SidecarError("INVALID_REQUEST", f"Invalid yt-dlp binary path: {new_path}")
        version = await get_binary_version(str(p), "--version")
        if not version:
            raise SidecarError("INVALID_REQUEST", "Failed to execute yt-dlp --version.")
        self.config.ytdlp_path = str(p)
        self.ytdlp_version = version
        return version

    async def shutdown(self, *, drain_timeout_sec: float = 5.0) -> int:
        if self._shutting_down:
            return 0
        self._shutting_down = True
        self._accepting_mcp = False
        return await drain_and_shutdown(
            store=self.store,
            workspace=self.workspace,
            events=self.events,
            process_registry=self.process_registry,
            cancelled_jobs=self._cancelled_jobs,
            tasks=self._tasks,
            drain_timeout_sec=drain_timeout_sec,
        )


__all__ = ["EventBus", "Orchestrator", "RuntimeConfig", "SSELogHandler"]
