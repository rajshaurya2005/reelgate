"""Atomic job creation, reconciliation, updates, and state transitions."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from sidecar.db.connection import DatabaseConnection
from sidecar.db.jobs_queries import JobsQueryRepository
from sidecar.db.models import (
    VALID_JOB_STATUSES,
    VALID_REFRAME_MODES,
    compute_request_hash,
    to_internal_job,
)
from sidecar.security import SidecarError, new_id, redact_text, utc_now_iso

_UPDATABLE_JOB_FIELDS = frozenset(
    {
        "title",
        "caption",
        "cover_timestamp_sec",
        "status",
        "progress_pct",
        "warnings",
        "scheduled_for",
        "local_video_path",
        "local_cover_path",
        "ig_media_id",
        "ig_permalink",
        "error_code",
        "error_message",
    }
)


class JobsMutationRepository:
    def __init__(self, db: DatabaseConnection, queries: JobsQueryRepository) -> None:
        self._db = db
        self._queries = queries

    def create_or_dedup_job(
        self,
        *,
        account_id: str,
        idempotency_key: str,
        video_id: str,
        canonical_url: str,
        caption: str,
        cover_timestamp_sec: float | None,
        force_repost: bool,
        approval_required: bool,
        title: str | None = None,
        clip_start_sec: float | None = None,
        clip_end_sec: float | None = None,
        reframe_mode: str = "original",
        scheduled_for: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        norm_start = None if clip_start_sec is None else float(clip_start_sec)
        norm_end = None if clip_end_sec is None else float(clip_end_sec)
        if reframe_mode not in VALID_REFRAME_MODES:
            raise SidecarError("INVALID_REQUEST", f"Invalid reframe_mode: {reframe_mode}")
        req_hash = compute_request_hash(
            account_id,
            video_id,
            caption,
            cover_timestamp_sec,
            force_repost,
            norm_start,
            norm_end,
            reframe_mode,
            scheduled_for,
        )
        now = utc_now_iso()
        job_id = new_id("job")

        with self._db.lock:
            self._db.begin_immediate()
            try:
                existing_key = self._db.conn.execute(
                    "SELECT * FROM jobs WHERE idempotency_key = ?", (idempotency_key,)
                ).fetchone()
                if existing_key is not None:
                    if existing_key["request_hash"] != req_hash:
                        self._db.conn.execute("ROLLBACK")
                        raise SidecarError(
                            "IDEMPOTENCY_CONFLICT",
                            f"idempotency_key '{idempotency_key}' was already used with a different request payload.",
                            http_status=409,
                        )
                    self._db.conn.execute("COMMIT")
                    return to_internal_job(existing_key), True

                if not force_repost:
                    existing_active = self._db.conn.execute(
                        """
                        SELECT job_id, status FROM jobs
                        WHERE account_id = ? AND video_id = ?
                          AND COALESCE(clip_start_sec, -1.0) = COALESCE(?, -1.0)
                          AND COALESCE(clip_end_sec, -1.0) = COALESCE(?, -1.0)
                          AND force_repost = 0
                          AND status NOT IN ('failed', 'rejected', 'cancelled')
                        LIMIT 1
                        """,
                        (account_id, video_id, norm_start, norm_end),
                    ).fetchone()
                    if existing_active is not None:
                        self._db.conn.execute("ROLLBACK")
                        raise SidecarError(
                            "DUPLICATE_CONTENT",
                            f"Video {video_id} is already posted or in-flight for account {account_id}.",
                            details={
                                "existing_job_id": existing_active["job_id"],
                                "existing_status": existing_active["status"],
                            },
                            http_status=409,
                        )

                self._db.conn.execute(
                    """
                    INSERT INTO jobs (
                        job_id, account_id, idempotency_key, request_hash,
                        video_id, canonical_url, title, caption, cover_timestamp_sec,
                        clip_start_sec, clip_end_sec, reframe_mode, scheduled_for,
                        force_repost, approval_required, status, progress_pct,
                        warnings_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', 0, '[]', ?, ?)
                    """,
                    (
                        job_id,
                        account_id,
                        idempotency_key,
                        req_hash,
                        video_id,
                        canonical_url,
                        title,
                        caption,
                        None if cover_timestamp_sec is None else float(cover_timestamp_sec),
                        norm_start,
                        norm_end,
                        reframe_mode,
                        scheduled_for,
                        1 if force_repost else 0,
                        1 if approval_required else 0,
                        now,
                        now,
                    ),
                )
                self._db.insert_audit(
                    actor="mcp",
                    event_type="job_created",
                    account_id=account_id,
                    job_id=job_id,
                    details={"video_id": video_id, "force_repost": bool(force_repost)},
                )
                row = self._db.conn.execute(
                    "SELECT * FROM jobs WHERE job_id = ?", (job_id,)
                ).fetchone()
                self._db.conn.execute("COMMIT")
                assert row is not None
                return to_internal_job(row), False
            except sqlite3.IntegrityError as exc:
                self._db.conn.execute("ROLLBACK")
                existing_key = self._db.conn.execute(
                    "SELECT * FROM jobs WHERE idempotency_key = ?", (idempotency_key,)
                ).fetchone()
                if existing_key is not None:
                    if existing_key["request_hash"] != req_hash:
                        raise SidecarError(
                            "IDEMPOTENCY_CONFLICT",
                            f"idempotency_key '{idempotency_key}' was already used with a different request payload.",
                            http_status=409,
                        ) from exc
                    return to_internal_job(existing_key), True
                if not force_repost:
                    raise SidecarError(
                        "DUPLICATE_CONTENT",
                        f"Video {video_id} is already posted or in-flight for account {account_id}.",
                        http_status=409,
                    ) from exc
                raise
            except SidecarError:
                raise
            except Exception:
                self._db.conn.execute("ROLLBACK")
                raise

    def update_job(self, job_id: str, **fields: Any) -> dict[str, Any] | None:
        updates: dict[str, Any] = {}
        for k, v in fields.items():
            if k not in _UPDATABLE_JOB_FIELDS:
                continue
            if k == "status":
                if v not in VALID_JOB_STATUSES:
                    raise SidecarError("INVALID_REQUEST", f"Invalid job status: {v}")
                updates["status"] = v
            elif k == "progress_pct":
                updates["progress_pct"] = max(0, min(100, int(v)))
            elif k == "warnings":
                updates["warnings_json"] = json.dumps(list(v or []), separators=(",", ":"))
            elif k == "error_message":
                updates["error_message"] = redact_text(str(v)) if v is not None else None
            else:
                updates[k] = v
        if not updates:
            return self._queries.get_job(job_id)
        updates["updated_at"] = utc_now_iso()
        assignments = ", ".join(f"{col} = ?" for col in updates)
        values = [*updates.values(), job_id]
        with self._db.lock:
            self._db.begin_immediate()
            try:
                cur = self._db.conn.execute(
                    f"UPDATE jobs SET {assignments} WHERE job_id = ?",
                    values,
                )
                if cur.rowcount == 0:
                    self._db.conn.execute("ROLLBACK")
                    return None
                row = self._db.conn.execute(
                    "SELECT * FROM jobs WHERE job_id = ?", (job_id,)
                ).fetchone()
                self._db.conn.execute("COMMIT")
            except Exception:
                self._db.conn.execute("ROLLBACK")
                raise
        return to_internal_job(row) if row is not None else None

    def transition_job(
        self,
        job_id: str,
        *,
        allowed_from: frozenset[str],
        to_status: str,
        actor: str,
        event_type: str,
        extra_fields: dict[str, Any] | None = None,
        conflict_code: str = "INVALID_STATE",
        conflict_message: str | None = None,
        audit_details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        extra = dict(extra_fields or {})
        extra["status"] = to_status
        extra["updated_at"] = utc_now_iso()
        if "error_message" in extra and extra["error_message"] is not None:
            extra["error_message"] = redact_text(str(extra["error_message"]))
        if "warnings" in extra:
            extra["warnings_json"] = json.dumps(
                list(extra.pop("warnings") or []), separators=(",", ":")
            )
        if "progress_pct" in extra:
            extra["progress_pct"] = max(0, min(100, int(extra["progress_pct"])))

        with self._db.lock:
            self._db.begin_immediate()
            try:
                row = self._db.conn.execute(
                    "SELECT * FROM jobs WHERE job_id = ?", (job_id,)
                ).fetchone()
                if row is None:
                    self._db.conn.execute("ROLLBACK")
                    raise SidecarError("JOB_NOT_FOUND", f"Job {job_id} not found.", http_status=404)
                current = row["status"]
                if current not in allowed_from:
                    self._db.conn.execute("ROLLBACK")
                    raise SidecarError(
                        conflict_code,
                        conflict_message
                        or f"Job {job_id} cannot transition from '{current}' to '{to_status}'.",
                        http_status=409,
                    )
                assignments = ", ".join(f"{col} = ?" for col in extra)
                values = [*extra.values(), job_id]
                self._db.conn.execute(f"UPDATE jobs SET {assignments} WHERE job_id = ?", values)
                self._db.insert_audit(
                    actor=actor,
                    event_type=event_type,
                    account_id=row["account_id"],
                    job_id=job_id,
                    details={
                        "from_status": current,
                        "to_status": to_status,
                        **(audit_details or {}),
                    },
                )
                updated = self._db.conn.execute(
                    "SELECT * FROM jobs WHERE job_id = ?", (job_id,)
                ).fetchone()
                self._db.conn.execute("COMMIT")
            except SidecarError:
                raise
            except Exception:
                self._db.conn.execute("ROLLBACK")
                raise
        assert updated is not None
        return to_internal_job(updated)
