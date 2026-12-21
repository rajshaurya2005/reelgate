"""SQLite WAL store for Insta-Agent (sole writer: Python sidecar)."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sidecar.security import SidecarError, new_id, redact_text, utc_now, utc_now_iso, utc_today_date

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

TERMINAL_JOB_STATUSES = frozenset({"succeeded", "failed", "rejected", "cancelled"})
DEDUP_IGNORED_STATUSES = frozenset({"failed", "rejected", "cancelled"})
NON_CANCELLABLE_STATUSES = frozenset({"uploading", "succeeded", "failed", "rejected", "cancelled"})
ACTIVE_JOB_STATUSES = frozenset(
    {"queued", "downloading", "transcoding", "awaiting_approval", "uploading"}
)
VALID_ACCOUNT_STATUSES = frozenset(
    {"ready", "needs_auth", "challenge_required", "rate_limited", "disabled"}
)
VALID_POSTING_MODES = frozenset({"approval_required", "auto_post"})
VALID_JOB_STATUSES = ACTIVE_JOB_STATUSES | TERMINAL_JOB_STATUSES


def compute_request_hash(
    account_id: str,
    video_id: str,
    caption: str,
    cover_timestamp_sec: float | None,
    force_repost: bool,
) -> str:
    """SHA-256 hex digest of canonical JSON payload per contract §6."""
    canonical = {
        "account_id": account_id,
        "video_id": video_id,
        "caption": caption,
        "cover_timestamp_sec": (
            None if cover_timestamp_sec is None else float(cover_timestamp_sec)
        ),
        "force_repost": bool(force_repost),
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except ValueError:
        return None


def _format_iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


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
    """Strict MCP projection matching docs/CONTRACT.md §5 (no local paths or secrets)."""
    return {
        "job_id": job["job_id"],
        "account_id": job["account_id"],
        "canonical_url": job["canonical_url"],
        "status": job["status"],
        "progress_pct": int(job["progress_pct"]),
        "ig_media_id": job.get("ig_media_id"),
        "ig_permalink": job.get("ig_permalink"),
        "error_code": job.get("error_code"),
        "error_message": job.get("error_message"),
        "created_at": job["created_at"],
        "updated_at": job["updated_at"],
    }


def to_mcp_account(account: dict[str, Any]) -> dict[str, Any]:
    """Strict MCP projection matching docs/CONTRACT.md §5 list_accounts output."""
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


class JobStore:
    """Thread-safe SQLite WAL writer using explicit BEGIN IMMEDIATE transactions."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(db_path.parent, 0o700)
        except OSError:
            pass
        # isolation_level=None gives us explicit BEGIN IMMEDIATE / COMMIT / ROLLBACK control.
        self._conn = sqlite3.connect(
            str(db_path),
            check_same_thread=False,
            isolation_level=None,
            timeout=5.0,
        )
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA busy_timeout=5000;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.executescript(schema_sql)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _begin_immediate(self) -> None:
        self._conn.execute("BEGIN IMMEDIATE")

    def _row_to_account(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        today = utc_today_date()
        window_date = d.get("daily_window_date")
        daily_count = int(d.get("daily_count") or 0) if window_date == today else 0
        daily_cap = int(d["daily_cap"])
        cooldown_until = d.get("cooldown_until")
        cooldown_dt = _parse_iso(cooldown_until)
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

    # --- Startup & audit ---

    def reconcile_interrupted_jobs(self) -> list[dict[str, Any]]:
        """Mark leftover downloading/transcoding jobs as failed (INTERRUPTED_BY_RESTART)."""
        now = utc_now_iso()
        updated: list[dict[str, Any]] = []
        with self._lock:
            self._begin_immediate()
            try:
                rows = self._conn.execute(
                    "SELECT * FROM jobs WHERE status IN ('downloading', 'transcoding')"
                ).fetchall()
                for row in rows:
                    self._conn.execute(
                        """
                        UPDATE jobs
                        SET status = 'failed',
                            error_code = 'INTERRUPTED_BY_RESTART',
                            error_message = 'Job was interrupted when the sidecar restarted.',
                            local_video_path = NULL,
                            local_cover_path = NULL,
                            updated_at = ?
                        WHERE job_id = ?
                        """,
                        (now, row["job_id"]),
                    )
                    self._insert_audit(
                        actor="system",
                        event_type="job_interrupted_by_restart",
                        account_id=row["account_id"],
                        job_id=row["job_id"],
                        details={"previous_status": row["status"]},
                    )
                    new_row = self._conn.execute(
                        "SELECT * FROM jobs WHERE job_id = ?", (row["job_id"],)
                    ).fetchone()
                    if new_row is not None:
                        updated.append(to_internal_job(new_row))
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        return updated

    def _insert_audit(
        self,
        *,
        actor: str,
        event_type: str,
        account_id: str | None = None,
        job_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO audit_log (ts, actor, event_type, account_id, job_id, details_json)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                utc_now_iso(),
                actor,
                event_type,
                account_id,
                job_id,
                json.dumps(details or {}, separators=(",", ":")),
            ),
        )

    def append_audit(
        self,
        *,
        actor: str,
        event_type: str,
        account_id: str | None = None,
        job_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            self._begin_immediate()
            try:
                self._insert_audit(
                    actor=actor,
                    event_type=event_type,
                    account_id=account_id,
                    job_id=job_id,
                    details=details,
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    # --- Accounts ---

    def create_account(
        self,
        *,
        account_id: str,
        label: str,
        handle: str,
        posting_mode: str = "approval_required",
        cooldown_minutes: int = 15,
        daily_cap: int = 5,
        style_hint: str | None = None,
        status: str = "needs_auth",
    ) -> dict[str, Any]:
        if posting_mode not in VALID_POSTING_MODES:
            raise SidecarError("INVALID_REQUEST", f"Invalid posting_mode: {posting_mode}")
        if status not in VALID_ACCOUNT_STATUSES:
            raise SidecarError("INVALID_REQUEST", f"Invalid account status: {status}")
        if cooldown_minutes < 0:
            raise SidecarError("INVALID_REQUEST", "cooldown_minutes must be >= 0")
        if daily_cap < 1:
            raise SidecarError("INVALID_REQUEST", "daily_cap must be >= 1")
        now = utc_now_iso()
        today = utc_today_date()
        with self._lock:
            self._begin_immediate()
            try:
                self._conn.execute(
                    """
                    INSERT INTO accounts_meta (
                        account_id, label, handle, status, posting_mode,
                        cooldown_minutes, daily_cap, style_hint, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        account_id,
                        label,
                        handle,
                        status,
                        posting_mode,
                        int(cooldown_minutes),
                        int(daily_cap),
                        style_hint,
                        now,
                        now,
                    ),
                )
                self._conn.execute(
                    """
                    INSERT INTO rate_limits (
                        account_id, cooldown_until, daily_window_date,
                        daily_count, consecutive_failures, last_post_at, updated_at
                    ) VALUES (?, NULL, ?, 0, 0, NULL, ?)
                    """,
                    (account_id, today, now),
                )
                self._insert_audit(
                    actor="user",
                    event_type="account_created",
                    account_id=account_id,
                    details={"posting_mode": posting_mode, "daily_cap": int(daily_cap)},
                )
                self._conn.execute("COMMIT")
            except sqlite3.IntegrityError as exc:
                self._conn.execute("ROLLBACK")
                raise SidecarError(
                    "ACCOUNT_EXISTS",
                    f"Account {account_id} already exists.",
                    http_status=409,
                ) from exc
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        account = self.get_account(account_id)
        assert account is not None
        return account

    def get_account(self, account_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT a.*, r.cooldown_until, r.daily_window_date, r.daily_count
                FROM accounts_meta a
                LEFT JOIN rate_limits r ON r.account_id = a.account_id
                WHERE a.account_id = ?
                """,
                (account_id,),
            ).fetchone()
        return self._row_to_account(row) if row is not None else None

    def list_accounts(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT a.*, r.cooldown_until, r.daily_window_date, r.daily_count
                FROM accounts_meta a
                LEFT JOIN rate_limits r ON r.account_id = a.account_id
                ORDER BY a.created_at ASC
                """
            ).fetchall()
        return [self._row_to_account(row) for row in rows]

    def update_account(self, account_id: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {
            "label",
            "handle",
            "posting_mode",
            "cooldown_minutes",
            "daily_cap",
            "style_hint",
            "status",
            "last_login_at",
            "last_error",
        }
        updates: dict[str, Any] = {k: v for k, v in fields.items() if k in allowed}
        if "posting_mode" in updates and updates["posting_mode"] not in VALID_POSTING_MODES:
            raise SidecarError("INVALID_REQUEST", f"Invalid posting_mode: {updates['posting_mode']}")
        if "status" in updates and updates["status"] not in VALID_ACCOUNT_STATUSES:
            raise SidecarError("INVALID_REQUEST", f"Invalid status: {updates['status']}")
        if "cooldown_minutes" in updates and int(updates["cooldown_minutes"]) < 0:
            raise SidecarError("INVALID_REQUEST", "cooldown_minutes must be >= 0")
        if "daily_cap" in updates and int(updates["daily_cap"]) < 1:
            raise SidecarError("INVALID_REQUEST", "daily_cap must be >= 1")
        if "last_error" in updates and updates["last_error"] is not None:
            updates["last_error"] = redact_text(str(updates["last_error"]))

        with self._lock:
            self._begin_immediate()
            try:
                exists = self._conn.execute(
                    "SELECT 1 FROM accounts_meta WHERE account_id = ?", (account_id,)
                ).fetchone()
                if exists is None:
                    self._conn.execute("ROLLBACK")
                    return None
                if updates:
                    updates["updated_at"] = utc_now_iso()
                    assignments = ", ".join(f"{col} = ?" for col in updates)
                    values = list(updates.values()) + [account_id]
                    self._conn.execute(
                        f"UPDATE accounts_meta SET {assignments} WHERE account_id = ?",
                        values,
                    )
                    self._insert_audit(
                        actor="user",
                        event_type="account_updated",
                        account_id=account_id,
                        details={"fields": sorted(updates.keys())},
                    )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        return self.get_account(account_id)

    def delete_account(self, account_id: str) -> tuple[bool, list[str]]:
        """Delete an account and return (existed, cancelled_job_ids)."""
        cancelled_ids: list[str] = []
        with self._lock:
            self._begin_immediate()
            try:
                exists = self._conn.execute(
                    "SELECT 1 FROM accounts_meta WHERE account_id = ?", (account_id,)
                ).fetchone()
                if exists is None:
                    self._conn.execute("ROLLBACK")
                    return False, []
                rows = self._conn.execute(
                    """
                    SELECT job_id FROM jobs
                    WHERE account_id = ?
                      AND status IN ('queued', 'downloading', 'transcoding', 'awaiting_approval')
                    """,
                    (account_id,),
                ).fetchall()
                cancelled_ids = [r["job_id"] for r in rows]
                self._conn.execute("DELETE FROM accounts_meta WHERE account_id = ?", (account_id,))
                self._insert_audit(
                    actor="user",
                    event_type="account_deleted",
                    account_id=account_id,
                    details={"cancelled_jobs": len(cancelled_ids)},
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        return True, cancelled_ids

    # --- Rate limits ---

    def check_rate_limit(self, account_id: str) -> tuple[bool, int | None]:
        """Return (allowed, retry_after_sec) for the account."""
        now = utc_now()
        today = now.date().isoformat()
        with self._lock:
            row = self._conn.execute(
                """
                SELECT a.daily_cap, r.cooldown_until, r.daily_window_date, r.daily_count
                FROM accounts_meta a
                LEFT JOIN rate_limits r ON r.account_id = a.account_id
                WHERE a.account_id = ?
                """,
                (account_id,),
            ).fetchone()
        if row is None:
            raise SidecarError("ACCOUNT_NOT_FOUND", f"Account {account_id} not found.", http_status=404)

        cooldown_dt = _parse_iso(row["cooldown_until"])
        if cooldown_dt is not None and cooldown_dt > now:
            retry_after = max(1, int((cooldown_dt - now).total_seconds()))
            return False, retry_after

        window_date = row["daily_window_date"]
        daily_count = int(row["daily_count"] or 0) if window_date == today else 0
        daily_cap = int(row["daily_cap"])
        if daily_count >= daily_cap:
            tomorrow = datetime(now.year, now.month, now.day, tzinfo=UTC) + timedelta(days=1)
            retry_after = max(1, int((tomorrow - now).total_seconds()))
            return False, retry_after
        return True, None

    def record_upload_success(self, account_id: str, cooldown_minutes: int) -> None:
        now = utc_now()
        now_iso = _format_iso(now)
        today = now.date().isoformat()
        cooldown_until = (
            _format_iso(now + timedelta(minutes=cooldown_minutes))
            if cooldown_minutes > 0
            else None
        )
        with self._lock:
            self._begin_immediate()
            try:
                row = self._conn.execute(
                    "SELECT daily_window_date, daily_count FROM rate_limits WHERE account_id = ?",
                    (account_id,),
                ).fetchone()
                if row is None:
                    self._conn.execute(
                        """
                        INSERT INTO rate_limits (
                            account_id, cooldown_until, daily_window_date,
                            daily_count, consecutive_failures, last_post_at, updated_at
                        ) VALUES (?, ?, ?, 1, 0, ?, ?)
                        """,
                        (account_id, cooldown_until, today, now_iso, now_iso),
                    )
                else:
                    prev_count = int(row["daily_count"]) if row["daily_window_date"] == today else 0
                    self._conn.execute(
                        """
                        UPDATE rate_limits
                        SET cooldown_until = ?,
                            daily_window_date = ?,
                            daily_count = ?,
                            consecutive_failures = 0,
                            last_post_at = ?,
                            updated_at = ?
                        WHERE account_id = ?
                        """,
                        (cooldown_until, today, prev_count + 1, now_iso, now_iso, account_id),
                    )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def record_upload_failure(
        self,
        account_id: str,
        *,
        rate_limited: bool = False,
        cooldown_minutes: int | None = None,
        new_account_status: str | None = None,
        last_error: str | None = None,
    ) -> None:
        now = utc_now()
        now_iso = _format_iso(now)
        today = now.date().isoformat()
        with self._lock:
            self._begin_immediate()
            try:
                row = self._conn.execute(
                    "SELECT cooldown_until, daily_window_date, daily_count, consecutive_failures "
                    "FROM rate_limits WHERE account_id = ?",
                    (account_id,),
                ).fetchone()
                if row is None:
                    failures = 1
                    cd_until = (
                        _format_iso(now + timedelta(minutes=cooldown_minutes))
                        if (rate_limited and cooldown_minutes)
                        else None
                    )
                    self._conn.execute(
                        """
                        INSERT INTO rate_limits (
                            account_id, cooldown_until, daily_window_date,
                            daily_count, consecutive_failures, last_post_at, updated_at
                        ) VALUES (?, ?, ?, 0, ?, NULL, ?)
                        """,
                        (account_id, cd_until, today, failures, now_iso),
                    )
                else:
                    failures = int(row["consecutive_failures"]) + 1
                    cd_until = row["cooldown_until"]
                    if rate_limited:
                        minutes = cooldown_minutes if cooldown_minutes is not None else min(120, 15 * failures)
                        cd_until = _format_iso(now + timedelta(minutes=max(1, minutes)))
                    self._conn.execute(
                        """
                        UPDATE rate_limits
                        SET cooldown_until = ?,
                            consecutive_failures = ?,
                            updated_at = ?
                        WHERE account_id = ?
                        """,
                        (cd_until, failures, now_iso, account_id),
                    )
                if new_account_status is not None:
                    self._conn.execute(
                        """
                        UPDATE accounts_meta
                        SET status = ?, last_error = ?, updated_at = ?
                        WHERE account_id = ?
                        """,
                        (
                            new_account_status,
                            redact_text(last_error) if last_error else None,
                            now_iso,
                            account_id,
                        ),
                    )
                elif last_error is not None:
                    self._conn.execute(
                        "UPDATE accounts_meta SET last_error = ?, updated_at = ? WHERE account_id = ?",
                        (redact_text(last_error), now_iso, account_id),
                    )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    # --- Jobs ---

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
    ) -> tuple[dict[str, Any], bool]:
        """Atomically enqueue a job or resolve idempotency/dedup collisions.

        Returns (job_dict, deduplicated).
        """
        req_hash = compute_request_hash(
            account_id=account_id,
            video_id=video_id,
            caption=caption,
            cover_timestamp_sec=cover_timestamp_sec,
            force_repost=force_repost,
        )
        now = utc_now_iso()
        job_id = new_id("job")

        with self._lock:
            self._begin_immediate()
            try:
                existing_key = self._conn.execute(
                    "SELECT * FROM jobs WHERE idempotency_key = ?", (idempotency_key,)
                ).fetchone()
                if existing_key is not None:
                    if existing_key["request_hash"] != req_hash:
                        self._conn.execute("ROLLBACK")
                        raise SidecarError(
                            "IDEMPOTENCY_CONFLICT",
                            f"idempotency_key '{idempotency_key}' was already used with a different request payload.",
                            http_status=409,
                        )
                    self._conn.execute("COMMIT")
                    return to_internal_job(existing_key), True

                if not force_repost:
                    existing_active = self._conn.execute(
                        """
                        SELECT job_id, status FROM jobs
                        WHERE account_id = ? AND video_id = ?
                          AND force_repost = 0
                          AND status NOT IN ('failed', 'rejected', 'cancelled')
                        LIMIT 1
                        """,
                        (account_id, video_id),
                    ).fetchone()
                    if existing_active is not None:
                        self._conn.execute("ROLLBACK")
                        raise SidecarError(
                            "DUPLICATE_CONTENT",
                            f"Video {video_id} is already posted or in-flight for account {account_id}.",
                            details={
                                "existing_job_id": existing_active["job_id"],
                                "existing_status": existing_active["status"],
                            },
                            http_status=409,
                        )

                self._conn.execute(
                    """
                    INSERT INTO jobs (
                        job_id, account_id, idempotency_key, request_hash,
                        video_id, canonical_url, title, caption, cover_timestamp_sec,
                        force_repost, approval_required, status, progress_pct,
                        warnings_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', 0, '[]', ?, ?)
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
                        1 if force_repost else 0,
                        1 if approval_required else 0,
                        now,
                        now,
                    ),
                )
                self._insert_audit(
                    actor="mcp",
                    event_type="job_created",
                    account_id=account_id,
                    job_id=job_id,
                    details={"video_id": video_id, "force_repost": bool(force_repost)},
                )
                row = self._conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
                self._conn.execute("COMMIT")
                assert row is not None
                return to_internal_job(row), False
            except sqlite3.IntegrityError as exc:
                self._conn.execute("ROLLBACK")
                # Defensive race fallback: re-check idempotency key or active dedup.
                existing_key = self._conn.execute(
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
                self._conn.execute("ROLLBACK")
                raise

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return to_internal_job(row) if row is not None else None

    def list_jobs(
        self,
        *,
        account_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        where: list[str] = []
        params: list[Any] = []
        if account_id:
            where.append("account_id = ?")
            params.append(account_id)
        if status:
            if status not in VALID_JOB_STATUSES:
                raise SidecarError("INVALID_REQUEST", f"Invalid job status: {status}")
            where.append("status = ?")
            params.append(status)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        safe_limit = max(1, min(200, int(limit)))
        safe_offset = max(0, int(offset))
        with self._lock:
            total_row = self._conn.execute(
                f"SELECT COUNT(*) AS cnt FROM jobs {clause}", params
            ).fetchone()
            total = int(total_row["cnt"]) if total_row is not None else 0
            rows = self._conn.execute(
                f"SELECT * FROM jobs {clause} ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                [*params, safe_limit, safe_offset],
            ).fetchall()
        return [to_internal_job(r) for r in rows], total

    def list_posted_accounts_for_video(self, video_id: str) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT DISTINCT account_id FROM jobs
                WHERE video_id = ?
                  AND status NOT IN ('failed', 'rejected', 'cancelled')
                ORDER BY account_id ASC
                """,
                (video_id,),
            ).fetchall()
        return [r["account_id"] for r in rows]

    def list_active_job_ids(self) -> set[str]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT job_id FROM jobs
                WHERE status IN ('queued', 'downloading', 'transcoding', 'awaiting_approval', 'uploading')
                """
            ).fetchall()
        return {r["job_id"] for r in rows}

    def list_in_flight_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM jobs
                WHERE status IN ('queued', 'downloading', 'transcoding', 'awaiting_approval', 'uploading')
                ORDER BY created_at ASC
                """
            ).fetchall()
        return [to_internal_job(r) for r in rows]

    def count_active_jobs(self) -> int:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM jobs
                WHERE status IN ('queued', 'downloading', 'transcoding', 'uploading')
                """
            ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    def update_job(self, job_id: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {
            "title",
            "caption",
            "status",
            "progress_pct",
            "warnings",
            "local_video_path",
            "local_cover_path",
            "ig_media_id",
            "ig_permalink",
            "error_code",
            "error_message",
        }
        updates: dict[str, Any] = {}
        for k, v in fields.items():
            if k not in allowed:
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
            return self.get_job(job_id)
        updates["updated_at"] = utc_now_iso()
        assignments = ", ".join(f"{col} = ?" for col in updates)
        values = list(updates.values()) + [job_id]
        with self._lock:
            self._begin_immediate()
            try:
                cur = self._conn.execute(
                    f"UPDATE jobs SET {assignments} WHERE job_id = ?",
                    values,
                )
                if cur.rowcount == 0:
                    self._conn.execute("ROLLBACK")
                    return None
                row = self._conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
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
        """Atomically transition job status if current status is in allowed_from."""
        extra = dict(extra_fields or {})
        extra["status"] = to_status
        extra["updated_at"] = utc_now_iso()
        if "error_message" in extra and extra["error_message"] is not None:
            extra["error_message"] = redact_text(str(extra["error_message"]))
        if "warnings" in extra:
            extra["warnings_json"] = json.dumps(list(extra.pop("warnings") or []), separators=(",", ":"))
        if "progress_pct" in extra:
            extra["progress_pct"] = max(0, min(100, int(extra["progress_pct"])))

        with self._lock:
            self._begin_immediate()
            try:
                row = self._conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
                if row is None:
                    self._conn.execute("ROLLBACK")
                    raise SidecarError("JOB_NOT_FOUND", f"Job {job_id} not found.", http_status=404)
                current = row["status"]
                if current not in allowed_from:
                    self._conn.execute("ROLLBACK")
                    raise SidecarError(
                        conflict_code,
                        conflict_message
                        or f"Job {job_id} cannot transition from '{current}' to '{to_status}'.",
                        http_status=409,
                    )
                assignments = ", ".join(f"{col} = ?" for col in extra)
                values = list(extra.values()) + [job_id]
                self._conn.execute(f"UPDATE jobs SET {assignments} WHERE job_id = ?", values)
                self._insert_audit(
                    actor=actor,
                    event_type=event_type,
                    account_id=row["account_id"],
                    job_id=job_id,
                    details={"from_status": current, "to_status": to_status, **(audit_details or {})},
                )
                updated = self._conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
                self._conn.execute("COMMIT")
            except SidecarError:
                raise
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        assert updated is not None
        return to_internal_job(updated)
