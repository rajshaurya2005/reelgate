"""Video inspection and reel submission validation/enqueuing workflows."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sidecar.core.events import EventBus
from sidecar.db.store import JobStore
from sidecar.engine.media import canonicalize_youtube_url
from sidecar.security import SidecarError, sanitize_caption


async def inspect_video_for_mcp(
    youtube_url: str,
    *,
    ytdlp_path: str,
    store: JobStore,
    inspect_metadata_fn: Callable[..., Any],
) -> dict[str, Any]:
    meta = await inspect_metadata_fn(youtube_url, ytdlp_path)
    already_posted = store.list_posted_accounts_for_video(meta.video_id)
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


async def submit_reel_job(
    *,
    accepting_mcp: bool,
    account_id: str,
    youtube_url: str,
    caption: str,
    idempotency_key: str,
    cover_timestamp_sec: float | None = None,
    force_repost: bool = False,
    store: JobStore,
    events: EventBus,
    schedule_media_fn: Callable[[str], None],
) -> dict[str, Any]:
    if not accepting_mcp:
        raise SidecarError("SHUTTING_DOWN", "Server is shutting down.", http_status=503)
    if not isinstance(idempotency_key, str) or not (8 <= len(idempotency_key) <= 128):
        raise SidecarError(
            "INVALID_REQUEST",
            "idempotency_key must be between 8 and 128 characters.",
        )
    video_id, canonical_url = canonicalize_youtube_url(youtube_url)
    cleaned_caption = sanitize_caption(caption)
    account = store.get_account(account_id)
    if account is None:
        raise SidecarError(
            "ACCOUNT_NOT_FOUND",
            f"Account '{account_id}' was not found. Call list_accounts for valid IDs.",
            http_status=404,
        )
    if account["status"] in {"disabled", "needs_auth", "challenge_required"}:
        raise SidecarError(
            "ACCOUNT_NOT_READY",
            (
                f"Account '{account_id}' is in status '{account['status']}'. "
                "Resolve in the reelgate app."
            ),
            http_status=409,
        )
    allowed, retry_after = store.check_rate_limit(account_id)
    if not allowed:
        raise SidecarError(
            "RATE_LIMITED",
            f"Account '{account_id}' is rate-limited or reached its daily cap.",
            retry_after_sec=retry_after,
            http_status=429,
        )
    approval_required = (account["posting_mode"] == "approval_required") or bool(force_repost)
    job, deduplicated = store.create_or_dedup_job(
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
    events.publish("job:updated", {"job": job})
    schedule_media_fn(job["job_id"])
    return {
        "job_id": job["job_id"],
        "status": "queued",
        "approval_required": approval_required,
        "canonical_url": canonical_url,
        "deduplicated": False,
    }
