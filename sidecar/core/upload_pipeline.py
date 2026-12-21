"""Serialized per-account Instagram Reel upload execution step."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sidecar.core.events import EventBus
from sidecar.db.store import JobStore
from sidecar.engine.instagram import ChallengeInfo, InstagramEngine
from sidecar.engine.workspace import WorkspaceManager
from sidecar.security import SidecarError, redact_text

logger = logging.getLogger("sidecar.orchestrator")


@dataclass(frozen=True)
class UploadPipelineDeps:
    store: JobStore
    workspace: WorkspaceManager
    ig_engine: InstagramEngine
    events: EventBus
    cancelled_jobs: set[str]
    pending_challenges: dict[str, ChallengeInfo]
    jobs_waiting_challenge: dict[str, set[str]]
    get_account_lock: Callable[[str], asyncio.Lock]


async def run_upload_job(job_id: str, deps: UploadPipelineDeps) -> None:
    job = deps.store.get_job(job_id)
    if job is None or job_id in deps.cancelled_jobs:
        return
    account_id = job["account_id"]
    lock = deps.get_account_lock(account_id)
    cleanup = True

    try:
        async with lock:
            current = deps.store.get_job(job_id)
            if current is None or job_id in deps.cancelled_jobs:
                return
            if current["status"] in {"cancelled", "rejected", "succeeded", "failed"}:
                return

            account = deps.store.get_account(account_id)
            if account is None:
                deps.store.update_job(
                    job_id,
                    status="failed",
                    error_code="ACCOUNT_NOT_FOUND",
                    error_message="Account no longer exists.",
                )
                return

            if account["status"] in {"disabled", "needs_auth", "challenge_required"}:
                failed = deps.store.update_job(
                    job_id,
                    status="failed",
                    error_code="ACCOUNT_NOT_READY",
                    error_message=f"Account is in status '{account['status']}'.",
                    local_video_path=None,
                    local_cover_path=None,
                )
                if failed:
                    deps.events.publish("job:updated", {"job": failed})
                return

            video_path_str = current.get("local_video_path")
            if not video_path_str:
                failed = deps.store.update_job(
                    job_id,
                    status="failed",
                    error_code="MEDIA_UNSUPPORTED",
                    error_message="Prepared media file is missing.",
                )
                if failed:
                    deps.events.publish("job:updated", {"job": failed})
                return

            video_path = deps.workspace.assert_within_root(Path(video_path_str))
            cover_path = (
                deps.workspace.assert_within_root(Path(current["local_cover_path"]))
                if current.get("local_cover_path")
                else None
            )

            uploading = deps.store.update_job(job_id, status="uploading", progress_pct=80)
            if uploading:
                deps.events.publish("job:updated", {"job": uploading})

            result, _ = await deps.ig_engine.upload_reel(
                account_id,
                video_path,
                current["caption"],
                cover_path,
            )

            deps.store.record_upload_success(account_id, account["cooldown_minutes"])
            succeeded = deps.store.update_job(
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
            deps.store.append_audit(
                actor="system",
                event_type="job_succeeded",
                account_id=account_id,
                job_id=job_id,
                details={"ig_media_id": result.media_id},
            )
            if succeeded:
                deps.events.publish("job:updated", {"job": succeeded})

    except SidecarError as exc:
        if exc.code == "IG_CHALLENGE_REQUIRED":
            cleanup = False
            challenge_payload = exc.details.get("challenge")
            if challenge_payload:
                deps.pending_challenges[account_id] = ChallengeInfo(**challenge_payload)
                deps.events.publish("account:challenge_required", challenge_payload)
            deps.jobs_waiting_challenge.setdefault(account_id, set()).add(job_id)
            deps.store.update_account(
                account_id, status="challenge_required", last_error=exc.message
            )
            paused = deps.store.update_job(
                job_id,
                status="awaiting_approval",
                error_code="IG_CHALLENGE_REQUIRED",
                error_message=exc.message,
            )
            if paused:
                deps.events.publish("job:updated", {"job": paused})
            return

        if exc.code == "RATE_LIMITED":
            cooldown_min = max(1, (exc.retry_after_sec or 900) // 60)
            deps.store.record_upload_failure(
                account_id,
                rate_limited=True,
                cooldown_minutes=cooldown_min,
                new_account_status="rate_limited",
                last_error=exc.message,
            )
        else:
            deps.store.record_upload_failure(account_id, last_error=exc.message)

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
        logger.exception("Unhandled upload error for %s", job_id)
        deps.store.record_upload_failure(account_id, last_error=str(exc))
        failed = deps.store.update_job(
            job_id,
            status="failed",
            error_code="IG_UPLOAD_FAILED",
            error_message=redact_text(str(exc)) or "Instagram upload failed.",
            local_video_path=None,
            local_cover_path=None,
        )
        if failed:
            deps.events.publish("job:updated", {"job": failed})
    finally:
        if cleanup:
            deps.workspace.cleanup_job_dir(job_id)
