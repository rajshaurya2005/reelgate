"""Constants, hashing, timestamp helpers, and API projections for the SQLite store."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sidecar.security import utc_now, utc_today_date

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

TERMINAL_JOB_STATUSES = frozenset({"succeeded", "failed", "rejected", "cancelled"})
DEDUP_IGNORED_STATUSES = frozenset({"failed", "rejected", "cancelled"})
NON_CANCELLABLE_STATUSES = frozenset({"uploading", "succeeded", "failed", "rejected", "cancelled"})
ACTIVE_JOB_STATUSES = frozenset(
    {"queued", "downloading", "transcoding", "awaiting_approval", "scheduled", "uploading"}
)
VALID_ACCOUNT_STATUSES = frozenset(
    {"ready", "needs_auth", "challenge_required", "rate_limited", "disabled"}
)
VALID_POSTING_MODES = frozenset({"approval_required", "auto_post"})
VALID_REFRAME_MODES = frozenset({"original", "center_crop", "blur_pad"})
VALID_JOB_STATUSES = ACTIVE_JOB_STATUSES | TERMINAL_JOB_STATUSES


def compute_request_hash(
    account_id: str,
    video_id: str,
    caption: str,
    cover_timestamp_sec: float | None,
    force_repost: bool,
    clip_start_sec: float | None = None,
    clip_end_sec: float | None = None,
    reframe_mode: str = "original",
    scheduled_for: str | None = None,
) -> str:
    canonical: dict[str, Any] = {
        "account_id": account_id,
        "video_id": video_id,
        "caption": caption,
        "cover_timestamp_sec": (
            None if cover_timestamp_sec is None else float(cover_timestamp_sec)
        ),
        "force_repost": bool(force_repost),
    }
    if clip_start_sec is not None:
        canonical["clip_start_sec"] = float(clip_start_sec)
    if clip_end_sec is not None:
        canonical["clip_end_sec"] = float(clip_end_sec)
    if reframe_mode and reframe_mode != "original":
        canonical["reframe_mode"] = reframe_mode
    if scheduled_for is not None:
        canonical["scheduled_for"] = str(scheduled_for)
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except ValueError:
        return None


def format_iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def row_to_account(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    today = utc_today_date()
    window_date = d.get("daily_window_date")
    daily_count = int(d.get("daily_count") or 0) if window_date == today else 0
    daily_cap = int(d["daily_cap"])
    cooldown_until = d.get("cooldown_until")
    cooldown_dt = parse_iso(cooldown_until)
    if cooldown_dt is not None and cooldown_dt <= utc_now():
        cooldown_until = None
    return {
        "account_id": d["account_id"],
        "label": d["label"],
        "handle": d["handle"],
        "status": d["status"],
        "posting_mode": d["posting_mode"],
        "cooldown_minutes": int(d["cooldown_minutes"]),
        "daily_cap": daily_cap,
        "daily_used": daily_count,
        "daily_remaining": max(0, daily_cap - daily_count),
        "cooldown_until": cooldown_until,
        "style_hint": d.get("style_hint"),
        "last_login_at": d.get("last_login_at"),
        "last_error": d.get("last_error"),
        "created_at": d["created_at"],
        "updated_at": d["updated_at"],
    }


def to_internal_job(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    raw_warnings = d.get("warnings_json", "[]")
    try:
        warnings = json.loads(raw_warnings) if isinstance(raw_warnings, str) else list(raw_warnings)
    except json.JSONDecodeError:
        warnings = []
    return {
        "job_id": d["job_id"],
        "account_id": d["account_id"],
        "idempotency_key": d["idempotency_key"],
        "video_id": d["video_id"],
        "canonical_url": d["canonical_url"],
        "title": d.get("title"),
        "caption": d["caption"],
        "cover_timestamp_sec": d.get("cover_timestamp_sec"),
        "clip_start_sec": d.get("clip_start_sec"),
        "clip_end_sec": d.get("clip_end_sec"),
        "reframe_mode": d.get("reframe_mode") or "original",
        "scheduled_for": d.get("scheduled_for"),
        "force_repost": bool(d["force_repost"]),
        "approval_required": bool(d["approval_required"]),
        "status": d["status"],
        "progress_pct": int(d["progress_pct"]),
        "warnings": warnings,
        "local_video_path": d.get("local_video_path"),
        "local_cover_path": d.get("local_cover_path"),
        "ig_media_id": d.get("ig_media_id"),
        "ig_permalink": d.get("ig_permalink"),
        "error_code": d.get("error_code"),
        "error_message": d.get("error_message"),
        "created_at": d["created_at"],
        "updated_at": d["updated_at"],
    }


def to_mcp_job_status(job: dict[str, Any]) -> dict[str, Any]:
    return {
        "job_id": job["job_id"],
        "account_id": job["account_id"],
        "canonical_url": job["canonical_url"],
        "status": job["status"],
        "progress_pct": int(job["progress_pct"]),
        "scheduled_for": job.get("scheduled_for"),
        "ig_media_id": job.get("ig_media_id"),
        "ig_permalink": job.get("ig_permalink"),
        "error_code": job.get("error_code"),
        "error_message": job.get("error_message"),
        "created_at": job["created_at"],
        "updated_at": job["updated_at"],
    }


def to_mcp_account(account: dict[str, Any]) -> dict[str, Any]:
    return {
        "account_id": account["account_id"],
        "label": account["label"],
        "handle": account["handle"],
        "status": account["status"],
        "posting_mode": account["posting_mode"],
        "style_hint": account.get("style_hint"),
        "cooldown_until": account.get("cooldown_until"),
        "daily_remaining": int(account["daily_remaining"]),
    }
