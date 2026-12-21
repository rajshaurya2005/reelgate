"""Job orchestrator: per-account locks, media semaphore, approval gate, challenges, SSE fan-out."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sidecar.db.store import NON_CANCELLABLE_STATUSES, JobStore
from sidecar.engine.instagram import ChallengeInfo, InstagramEngine, LoginResult
from sidecar.engine.media import (
    canonicalize_youtube_url,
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
    utc_now_iso,
)

logger = logging.getLogger("sidecar.orchestrator")


@dataclass
class RuntimeConfig:
    internal_secret: str
    internal_port: int
    mcp_port: int
    vault_callback_url: str
    data_dir: Path
    ffmpeg_path: str
    ffprobe_path: str
    ytdlp_path: str


class EventBus:
    """Async SSE fan-out bus."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[tuple[str, dict[str, Any]]]] = set()

    def subscribe(self) -> asyncio.Queue[tuple[str, dict[str, Any]]]:
        q: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue(maxsize=256)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[tuple[str, dict[str, Any]]]) -> None:
        self._subscribers.discard(q)

    def publish(self, event: str, payload: dict[str, Any]) -> None:
        dead: list[asyncio.Queue[tuple[str, dict[str, Any]]]] = []
        for q in self._subscribers:
            try:
                q.put_nowait((event, payload))
            except asyncio.QueueFull:
                dead.append(q)
        for q in dead:
            self._subscribers.discard(q)


class SSELogHandler(logging.Handler):
    """Forwards redacted log records to SSE subscribers."""

    def __init__(self, event_bus: EventBus) -> None:
        super().__init__()
        self._bus = event_bus

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._bus.publish(
                "log:line",
                {
                    "ts": utc_now_iso(),
                    "level": record.levelname,
                    "logger": record.name,
                    "message": redact_text(record.getMessage()),
                },
            )
        except Exception:
            pass


class Orchestrator:
    """Coordinates media jobs, per-account upload serialization, approval gate, and shutdown."""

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
        import time

        self._started_at = time.monotonic()
        interrupted = self.store.reconcile_interrupted_jobs()
        for job in interrupted:
            self.events.publish("job:updated", {"job": job})
        active_ids = self.store.list_active_job_ids()
        self.workspace.sweep_orphans(active_ids)
        self.ytdlp_version = await get_binary_version(self.config.ytdlp_path, "--version")
        self.ffmpeg_version = await get_binary_version(self.config.ffmpeg_path, "-version")

    @property
    def uptime_sec(self) -> float:
        import time

        return max(0.0, round(time.monotonic() - self._started_at, 1)) if self._started_at else 0.0

    @property
    def accepting_mcp(self) -> bool:
        return self._accepting_mcp

    # --- Tool / API operations ---

    async def inspect_video(self, youtube_url: str) -> dict[str, Any]:
        meta = await inspect_video_metadata(youtube_url, self.config.ytdlp_path)
        already_posted = self.store.list_posted_accounts_for_video(meta.video_id)
        return {
            "video_id": meta.video_id,
            "canonical_url": meta.canonical_url,
            "title": meta.title,
            "duration_sec": meta.duration_sec,
            "width": meta.width,
            "height": meta.height,
            "aspect_ratio": meta.aspect_ratio,
            "reel_compatible": meta.reel_compatible,
            "warnings": meta.warnings,
            "already_posted_accounts": already_posted,
        }

    async def submit_reel(
        self,
        *,
        account_id: str,
        youtube_url: str,
        caption: str,
        idempotency_key: str,
        cover_timestamp_sec: float | None = None,
        force_repost: bool = False,
    ) -> dict[str, Any]:
        if not self._accepting_mcp:
            raise SidecarError("SHUTTING_DOWN", "Server is shutting down.", http_status=503)

        if not isinstance(idempotency_key, str) or not (8 <= len(idempotency_key) <= 128):
            raise SidecarError(
                "INVALID_REQUEST",
                "idempotency_key must be between 8 and 128 characters.",
            )

        video_id, canonical_url = canonicalize_youtube_url(youtube_url)
        cleaned_caption = sanitize_caption(caption)

        account = self.store.get_account(account_id)
        if account is None:
            raise SidecarError(
                "ACCOUNT_NOT_FOUND",
                f"Account '{account_id}' was not found. Call list_accounts for valid IDs.",
                http_status=404,
            )

        if account["status"] in {"disabled", "needs_auth", "challenge_required"}:
            raise SidecarError(
                "ACCOUNT_NOT_READY",
                f"Account '{account_id}' is in status '{account['status']}'. Resolve in the Insta-Agent app.",
                http_status=409,
            )

        allowed, retry_after = self.store.check_rate_limit(account_id)
        if not allowed:
            raise SidecarError(
                "RATE_LIMITED",
                f"Account '{account_id}' is rate-limited or reached its daily cap.",
                retry_after_sec=retry_after,
                http_status=429,
            )

        # Contract: force_repost=true ALWAYS forces the approval gate.
        approval_required = (account["posting_mode"] == "approval_required") or bool(force_repost)

        job, deduplicated = self.store.create_or_dedup_job(
            account_id=account_id,
            idempotency_key=idempotency_key,
            video_id=video_id,
            canonical_url=canonical_url,
            caption=cleaned_caption,
            cover_timestamp_sec=cover_timestamp_sec,
            force_repost=bool(force_repost),
            approval_required=approval_required,
        )

        if deduplicated:
            status = "awaiting_approval" if job["status"] == "awaiting_approval" else "duplicate"
            return {
                "job_id": job["job_id"],
                "status": status,
                "approval_required": bool(job["approval_required"]),
                "canonical_url": job["canonical_url"],
                "deduplicated": True,
            }

        self.events.publish("job:updated", {"job": job})
        self._schedule_media_job(job["job_id"])
        return {
            "job_id": job["job_id"],
            "status": "queued",
            "approval_required": approval_required,
            "canonical_url": canonical_url,
            "deduplicated": False,
        }

    def _schedule_media_job(self, job_id: str) -> None:
        task = asyncio.create_task(self._run_media_pipeline(job_id), name=f"media:{job_id}")
        self._tasks[job_id] = task
        task.add_done_callback(lambda _t: self._tasks.pop(job_id, None))

    def _schedule_upload_job(self, job_id: str) -> None:
        task = asyncio.create_task(self._run_upload(job_id), name=f"upload:{job_id}")
        self._tasks[job_id] = task
        task.add_done_callback(lambda _t: self._tasks.pop(job_id, None))

    async def _run_media_pipeline(self, job_id: str) -> None:
        job = self.store.get_job(job_id)
        if job is None or job_id in self._cancelled_jobs or job["status"] != "queued":
            return

        keep_workspace = False
        job_dir: Path | None = None
        try:
            async with self._media_sem:
                if job_id in self._cancelled_jobs:
                    return
                current = self.store.get_job(job_id)
                if current is None or current["status"] != "queued":
                    return

                job_dir = self.workspace.create_job_dir(job_id)
                updated = self.store.update_job(job_id, status="downloading", progress_pct=10)
                if updated:
                    self.events.publish("job:updated", {"job": updated})

                source_path = await download_video(
                    current["canonical_url"],
                    job_dir,
                    self.config.ytdlp_path,
                    process_registry=self.process_registry,
                    job_id=job_id,
                )

                if job_id in self._cancelled_jobs:
                    return

                updated = self.store.update_job(job_id, status="transcoding", progress_pct=35)
                if updated:
                    self.events.publish("job:updated", {"job": updated})

                reel_path, probe = await prepare_reel_media(
                    source_path,
                    job_dir,
                    self.config.ffmpeg_path,
                    self.config.ffprobe_path,
                    process_registry=self.process_registry,
                    job_id=job_id,
                )

                if job_id in self._cancelled_jobs:
                    return

                cover_path = job_dir / "cover.jpg"
                await extract_cover(
                    reel_path,
                    cover_path,
                    self.config.ffmpeg_path,
                    timestamp_sec=current.get("cover_timestamp_sec"),
                    duration_sec=probe.duration_sec,
                    process_registry=self.process_registry,
                    job_id=job_id,
                )
                cover_str = str(cover_path) if cover_path.exists() else None

                if current["approval_required"]:
                    keep_workspace = True
                    updated = self.store.update_job(
                        job_id,
                        status="awaiting_approval",
                        progress_pct=60,
                        warnings=probe.warnings,
                        local_video_path=str(reel_path),
                        local_cover_path=cover_str,
                    )
                    if updated:
                        self.events.publish("job:updated", {"job": updated})
                        self.events.publish(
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

                # auto_post path: keep workspace and hand off to upload queue.
                keep_workspace = True
                updated = self.store.update_job(
                    job_id,
                    progress_pct=65,
                    warnings=probe.warnings,
                    local_video_path=str(reel_path),
                    local_cover_path=cover_str,
                )
                if updated:
                    self.events.publish("job:updated", {"job": updated})
                self._schedule_upload_job(job_id)

        except asyncio.CancelledError:
            keep_workspace = False
            raise
        except SidecarError as exc:
            if job_id in self._cancelled_jobs:
                return
            failed = self.store.update_job(
                job_id,
                status="failed",
                error_code=exc.code,
                error_message=exc.message,
                local_video_path=None,
                local_cover_path=None,
            )
            if failed:
                self.events.publish("job:updated", {"job": failed})
        except Exception as exc:
            if job_id in self._cancelled_jobs:
                return
            logger.exception("Unhandled media pipeline error for %s", job_id)
            failed = self.store.update_job(
                job_id,
                status="failed",
                error_code="MEDIA_UNSUPPORTED",
                error_message=redact_text(str(exc)) or "Unexpected media processing error.",
                local_video_path=None,
                local_cover_path=None,
            )
            if failed:
                self.events.publish("job:updated", {"job": failed})
        finally:
            if not keep_workspace and job_dir is not None:
                self.workspace.cleanup_job_dir(job_id)

    async def _run_upload(self, job_id: str) -> None:
        job = self.store.get_job(job_id)
        if job is None or job_id in self._cancelled_jobs:
            return
        account_id = job["account_id"]
        lock = self._get_account_lock(account_id)
        cleanup = True

        try:
            async with lock:
                current = self.store.get_job(job_id)
                if current is None or job_id in self._cancelled_jobs:
                    return
                if current["status"] in {"cancelled", "rejected", "succeeded", "failed"}:
                    return

                account = self.store.get_account(account_id)
                if account is None:
                    self.store.update_job(
                        job_id,
                        status="failed",
                        error_code="ACCOUNT_NOT_FOUND",
                        error_message="Account no longer exists.",
                    )
                    return

                if account["status"] in {"disabled", "needs_auth", "challenge_required"}:
                    failed = self.store.update_job(
                        job_id,
                        status="failed",
                        error_code="ACCOUNT_NOT_READY",
                        error_message=f"Account is in status '{account['status']}'.",
                        local_video_path=None,
                        local_cover_path=None,
                    )
                    if failed:
                        self.events.publish("job:updated", {"job": failed})
                    return

                video_path_str = current.get("local_video_path")
                if not video_path_str:
                    failed = self.store.update_job(
                        job_id,
                        status="failed",
                        error_code="MEDIA_UNSUPPORTED",
                        error_message="Prepared media file is missing.",
                    )
                    if failed:
                        self.events.publish("job:updated", {"job": failed})
                    return

                video_path = self.workspace.assert_within_root(Path(video_path_str))
                cover_path = (
                    self.workspace.assert_within_root(Path(current["local_cover_path"]))
                    if current.get("local_cover_path")
                    else None
                )

                uploading = self.store.update_job(job_id, status="uploading", progress_pct=80)
                if uploading:
                    self.events.publish("job:updated", {"job": uploading})

                result, _ = await self.ig_engine.upload_reel(
                    account_id,
                    video_path,
                    current["caption"],
                    cover_path,
                )

                self.store.record_upload_success(account_id, account["cooldown_minutes"])
                succeeded = self.store.update_job(
                    job_id,
                    status="succeeded",
                    progress_pct=100,
                    ig_media_id=result.media_id,
                    ig_permalink=result.permalink,
                    error_code=None,
                    error_message=None,
                    local_video_path=None,
                    local_cover_path=None,
                )
                self.store.append_audit(
                    actor="system",
                    event_type="job_succeeded",
                    account_id=account_id,
                    job_id=job_id,
                    details={"ig_media_id": result.media_id},
                )
                if succeeded:
                    self.events.publish("job:updated", {"job": succeeded})

        except SidecarError as exc:
            if exc.code == "IG_CHALLENGE_REQUIRED":
                cleanup = False  # Keep media on disk to resume upload after challenge resolution.
                challenge_payload = exc.details.get("challenge")
                if challenge_payload:
                    self._pending_challenges[account_id] = ChallengeInfo(**challenge_payload)
                    self.events.publish("account:challenge_required", challenge_payload)
                self._jobs_waiting_challenge.setdefault(account_id, set()).add(job_id)
                self.store.update_account(
                    account_id, status="challenge_required", last_error=exc.message
                )
                paused = self.store.update_job(
                    job_id,
                    status="awaiting_approval",
                    error_code="IG_CHALLENGE_REQUIRED",
                    error_message=exc.message,
                )
                if paused:
                    self.events.publish("job:updated", {"job": paused})
                return

            if exc.code == "RATE_LIMITED":
                cooldown_min = max(1, (exc.retry_after_sec or 900) // 60)
                self.store.record_upload_failure(
                    account_id,
                    rate_limited=True,
                    cooldown_minutes=cooldown_min,
                    new_account_status="rate_limited",
                    last_error=exc.message,
                )
            else:
                self.store.record_upload_failure(account_id, last_error=exc.message)

            failed = self.store.update_job(
                job_id,
                status="failed",
                error_code=exc.code,
                error_message=exc.message,
                local_video_path=None,
                local_cover_path=None,
            )
            if failed:
                self.events.publish("job:updated", {"job": failed})
        except Exception as exc:
            logger.exception("Unhandled upload error for %s", job_id)
            self.store.record_upload_failure(account_id, last_error=str(exc))
            failed = self.store.update_job(
                job_id,
                status="failed",
                error_code="IG_UPLOAD_FAILED",
                error_message=redact_text(str(exc)) or "Instagram upload failed.",
                local_video_path=None,
                local_cover_path=None,
            )
            if failed:
                self.events.publish("job:updated", {"job": failed})
        finally:
            if cleanup:
                self.workspace.cleanup_job_dir(job_id)

    # --- Approval / rejection / cancel ---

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
            extra_fields={
                "local_video_path": None,
                "local_cover_path": None,
            },
            conflict_code="JOB_NOT_CANCELLABLE",
            conflict_message=f"Job {job_id} cannot be cancelled because it is uploading or already finished.",
        )
        self._cancelled_jobs.add(job_id)
        self.process_registry.kill_job(job_id)
        task = self._tasks.pop(job_id, None)
        if task is not None and not task.done():
            task.cancel()
        self.workspace.cleanup_job_dir(job_id)
        # Ensure status remains consistent if job was in challenge wait set.
        for jobs in self._jobs_waiting_challenge.values():
            jobs.discard(job_id)
        if updated["status"] not in NON_CANCELLABLE_STATUSES:
            updated = self.store.get_job(job_id) or updated
        self.events.publish("job:updated", {"job": updated})
        return updated

    # --- Accounts & challenges ---

    async def test_login(self, account_id: str) -> LoginResult:
        account = self.store.get_account(account_id)
        if account is None:
            raise SidecarError("ACCOUNT_NOT_FOUND", f"Account {account_id} not found.", http_status=404)
        res = await self.ig_engine.test_login(account_id)
        if res.ok and res.status == "ready":
            self.store.update_account(
                account_id,
                status="ready",
                handle=res.handle or account["handle"],
                last_login_at=utc_now_iso(),
                last_error=None,
            )
            self._pending_challenges.pop(account_id, None)
        elif res.status == "challenge_required" and res.challenge is not None:
            self._pending_challenges[account_id] = res.challenge
            self.store.update_account(
                account_id, status="challenge_required", last_error=res.error
            )
            self.events.publish("account:challenge_required", res.challenge.to_event_payload())
        else:
            self.store.update_account(account_id, status="needs_auth", last_error=res.error)
        return res

    async def resolve_challenge(
        self,
        account_id: str,
        *,
        code: str | None = None,
        action: str | None = None,
    ) -> LoginResult:
        account = self.store.get_account(account_id)
        if account is None:
            raise SidecarError("ACCOUNT_NOT_FOUND", f"Account {account_id} not found.", http_status=404)
        res = await self.ig_engine.resolve_challenge(account_id, code=code, action=action)
        if res.ok and res.status == "ready":
            self.store.update_account(
                account_id,
                status="ready",
                handle=res.handle or account["handle"],
                last_login_at=utc_now_iso(),
                last_error=None,
            )
            self._pending_challenges.pop(account_id, None)
            waiting = self._jobs_waiting_challenge.pop(account_id, set())
            for job_id in sorted(waiting):
                job = self.store.get_job(job_id)
                if job and job["status"] == "awaiting_approval" and job.get("error_code") == "IG_CHALLENGE_REQUIRED":
                    resumed = self.store.update_job(
                        job_id,
                        status="queued",
                        error_code=None,
                        error_message=None,
                    )
                    if resumed:
                        self.events.publish("job:updated", {"job": resumed})
                    self._schedule_upload_job(job_id)
        elif res.status == "challenge_required" and res.challenge is not None:
            self._pending_challenges[account_id] = res.challenge
            self.store.update_account(
                account_id, status="challenge_required", last_error=res.error
            )
            self.events.publish("account:challenge_required", res.challenge.to_event_payload())
        else:
            self.store.update_account(account_id, status="needs_auth", last_error=res.error)
        return res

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

        in_flight = self.store.list_in_flight_jobs()
        drained = 0
        for job in in_flight:
            if job["status"] in {"downloading", "transcoding"}:
                self._cancelled_jobs.add(job["job_id"])
                self.process_registry.kill_job(job["job_id"])
                updated = self.store.update_job(
                    job["job_id"],
                    status="failed",
                    error_code="INTERRUPTED_BY_RESTART",
                    error_message="Sidecar shut down while processing this job.",
                    local_video_path=None,
                    local_cover_path=None,
                )
                if updated:
                    self.events.publish("job:updated", {"job": updated})
                self.workspace.cleanup_job_dir(job["job_id"])
                drained += 1

        pending_tasks = [t for t in self._tasks.values() if not t.done()]
        if pending_tasks:
            done, still_pending = await asyncio.wait(pending_tasks, timeout=drain_timeout_sec)
            drained += len(done)
            for t in still_pending:
                t.cancel()
        self.process_registry.kill_all()
        return drained
