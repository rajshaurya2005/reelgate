"""Scheduled publishing validation, approval scheduling workflow, and background dispatcher."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sidecar.core.events import EventBus
from sidecar.db.models import format_iso, parse_iso
from sidecar.db.store import JobStore
from sidecar.engine.workspace import WorkspaceManager
from sidecar.security import SidecarError, sanitize_caption, utc_now, utc_now_iso

logger = logging.getLogger("sidecar.scheduler")

MAX_SCHEDULE_DAYS = 30
DEFAULT_POLL_INTERVAL_SEC = 15.0


def validate_scheduled_for(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise SidecarError(
            "INVALID_REQUEST",
            "scheduled_for must be a valid RFC3339/ISO-8601 UTC timestamp.",
        )
    raw = value.strip()
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SidecarError(
            "INVALID_REQUEST",
            "scheduled_for must be a valid RFC3339/ISO-8601 UTC timestamp.",
        ) from exc
    if dt.tzinfo is None:
        raise SidecarError(
            "INVALID_REQUEST",
            "scheduled_for must include a timezone offset or trailing 'Z'.",
        )
    utc_dt = dt.astimezone(UTC)
    now = utc_now()
    if utc_dt <= now:
        raise SidecarError("INVALID_REQUEST", "scheduled_for must be in the future.")
    if utc_dt > now + timedelta(days=MAX_SCHEDULE_DAYS):
        raise SidecarError(
            "INVALID_REQUEST",
            f"scheduled_for must be within {MAX_SCHEDULE_DAYS} days.",
        )
    return format_iso(utc_dt)


def is_future_iso(ts: str | None) -> bool:
    dt = parse_iso(ts)
    return dt is not None and dt > utc_now()


async def approve_job_workflow(
    job_id: str,
    *,
    caption: str | None = None,
    scheduled_for: Any = None,
    store: JobStore,
    events: EventBus,
    schedule_upload_fn: Callable[[str], None],
) -> dict[str, Any]:
    job = store.get_job(job_id)
    if job is None:
        raise SidecarError("JOB_NOT_FOUND", f"Job {job_id} not found.", http_status=404)
    if job["status"] != "awaiting_approval":
        raise SidecarError(
            "INVALID_STATE",
            f"Job {job_id} is not awaiting approval.",
            http_status=409,
        )

    if scheduled_for == "":
        target_ts: str | None = None
    elif scheduled_for is not None:
        target_ts = validate_scheduled_for(scheduled_for)
    else:
        existing_ts = job.get("scheduled_for")
        target_ts = (
            format_iso(parse_iso(existing_ts) or utc_now()) if is_future_iso(existing_ts) else None
        )

    extra: dict[str, Any] = {"progress_pct": 70, "error_code": None, "error_message": None}
    if caption is not None:
        extra["caption"] = sanitize_caption(caption)

    if target_ts is not None:
        extra["scheduled_for"] = target_ts
        updated = store.transition_job(
            job_id,
            allowed_from=frozenset({"awaiting_approval"}),
            to_status="scheduled",
            actor="user",
            event_type="job_scheduled",
            extra_fields=extra,
            conflict_code="INVALID_STATE",
            conflict_message=f"Job {job_id} is not awaiting approval.",
            audit_details={"scheduled_for": target_ts},
        )
        events.publish("job:updated", {"job": updated})
        return updated

    extra["scheduled_for"] = None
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


async def reject_job_workflow(
    job_id: str,
    *,
    reason: str | None = None,
    store: JobStore,
    workspace: WorkspaceManager,
    events: EventBus,
    cancelled_jobs: set[str],
    redact_fn: Callable[[str], str],
) -> dict[str, Any]:
    cancelled_jobs.add(job_id)
    safe_reason = redact_fn(reason) if reason else None
    updated = store.transition_job(
        job_id,
        allowed_from=frozenset({"awaiting_approval"}),
        to_status="rejected",
        actor="user",
        event_type="job_rejected",
        extra_fields={
            "error_code": "REJECTED_BY_USER",
            "error_message": safe_reason or "Rejected by user.",
            "local_video_path": None,
            "local_cover_path": None,
        },
        conflict_code="INVALID_STATE",
        conflict_message=f"Job {job_id} is not awaiting approval.",
        audit_details={"reason": safe_reason} if safe_reason else None,
    )
    workspace.cleanup_job_dir(job_id)
    events.publish("job:updated", {"job": updated})
    return updated


async def process_due_scheduled_jobs(
    *,
    store: JobStore,
    workspace: WorkspaceManager,
    events: EventBus,
    schedule_upload_fn: Callable[[str], None],
    now_iso: str | None = None,
) -> int:
    due_jobs = store.list_due_scheduled_jobs(now_iso or utc_now_iso())
    dispatched = 0
    dispatched_accounts: set[str] = set()
    for job in due_jobs:
        job_id = job["job_id"]
        account_id = job["account_id"]
        account = store.get_account(account_id)
        if account is None or account["status"] == "disabled":
            try:
                failed = store.transition_job(
                    job_id,
                    allowed_from=frozenset({"scheduled"}),
                    to_status="failed",
                    actor="system",
                    event_type="job_schedule_failed",
                    extra_fields={
                        "error_code": "ACCOUNT_NOT_READY",
                        "error_message": f"Account '{account_id}' is missing or disabled.",
                        "local_video_path": None,
                        "local_cover_path": None,
                    },
                )
            except SidecarError:
                continue
            workspace.cleanup_job_dir(job_id)
            events.publish("job:updated", {"job": failed})
            continue

        if account["status"] in {"needs_auth", "challenge_required"}:
            continue

        if account_id in dispatched_accounts:
            continue

        allowed, _retry_after = store.check_rate_limit(account_id)
        if not allowed:
            continue

        try:
            updated = store.transition_job(
                job_id,
                allowed_from=frozenset({"scheduled"}),
                to_status="queued",
                actor="system",
                event_type="job_schedule_triggered",
                extra_fields={"progress_pct": 70, "error_code": None, "error_message": None},
            )
        except SidecarError:
            continue
        events.publish("job:updated", {"job": updated})
        schedule_upload_fn(job_id)
        dispatched_accounts.add(account_id)
        dispatched += 1
    return dispatched


class JobScheduler:
    def __init__(
        self,
        *,
        store: JobStore,
        workspace: WorkspaceManager,
        events: EventBus,
        schedule_upload_fn: Callable[[str], None],
        poll_interval_sec: float = DEFAULT_POLL_INTERVAL_SEC,
    ) -> None:
        self._store = store
        self._workspace = workspace
        self._events = events
        self._schedule_upload_fn = schedule_upload_fn
        self.poll_interval_sec = max(0.05, float(poll_interval_sec))
        self._task: asyncio.Task[None] | None = None

    async def tick(self, *, now_iso: str | None = None) -> int:
        return await process_due_scheduled_jobs(
            store=self._store,
            workspace=self._workspace,
            events=self._events,
            schedule_upload_fn=self._schedule_upload_fn,
            now_iso=now_iso,
        )

    async def _run_loop(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Scheduled job poll tick failed")
            await asyncio.sleep(self.poll_interval_sec)

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run_loop(), name="job-scheduler")

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
