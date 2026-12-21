"""Video inspection and reel submission validation/enqueuing workflows."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from sidecar.core.events import EventBus
from sidecar.core.scheduler import validate_scheduled_for
from sidecar.db.store import VALID_REFRAME_MODES, JobStore
from sidecar.engine.media import MAX_DURATION_SEC, MIN_DURATION_SEC, canonicalize_youtube_url
from sidecar.security import SidecarError, sanitize_caption


def _to_finite_float(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SidecarError("INVALID_REQUEST", f"{field_name} must be a finite number.")
    result = float(value)
    if not math.isfinite(result):
        raise SidecarError("INVALID_REQUEST", f"{field_name} must be a finite number.")
    return result


def validate_clip_bounds(
    clip_start_sec: Any,
    clip_end_sec: Any,
) -> tuple[float | None, float | None]:
    if clip_start_sec is None and clip_end_sec is None:
        return None, None
    if clip_start_sec is not None and clip_end_sec is None:
        raise SidecarError(
            "INVALID_REQUEST",
            "clip_end_sec is required when clip_start_sec is provided.",
        )
    start = 0.0 if clip_start_sec is None else _to_finite_float(clip_start_sec, "clip_start_sec")
    end = _to_finite_float(clip_end_sec, "clip_end_sec")
    if start < 0.0:
        raise SidecarError("INVALID_REQUEST", "clip_start_sec must be >= 0.")
    if end <= 0.0 or end <= start:
        raise SidecarError("INVALID_REQUEST", "clip_end_sec must be greater than clip_start_sec.")
    duration = end - start
    if duration < MIN_DURATION_SEC or duration > MAX_DURATION_SEC:
        raise SidecarError(
            "INVALID_REQUEST",
            (
                f"Clip duration {duration:.1f}s must be between "
                f"{MIN_DURATION_SEC:.0f}s and {MAX_DURATION_SEC:.0f}s."
            ),
        )
    return start, end


def validate_reframe_mode(reframe_mode: Any) -> str:
    if reframe_mode is None:
        return "original"
    if not isinstance(reframe_mode, str) or reframe_mode not in VALID_REFRAME_MODES:
        raise SidecarError(
            "INVALID_REQUEST",
            "reframe_mode must be one of: original, center_crop, blur_pad.",
        )
    return reframe_mode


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
    clip_start_sec: Any = None,
    clip_end_sec: Any = None,
    reframe_mode: Any = None,
    scheduled_for: Any = None,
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
    norm_clip_start, norm_clip_end = validate_clip_bounds(clip_start_sec, clip_end_sec)
    norm_reframe_mode = validate_reframe_mode(reframe_mode)
    norm_scheduled_for = validate_scheduled_for(scheduled_for)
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
    if norm_scheduled_for is None:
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
        clip_start_sec=norm_clip_start,
        clip_end_sec=norm_clip_end,
        reframe_mode=norm_reframe_mode,
        scheduled_for=norm_scheduled_for,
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
