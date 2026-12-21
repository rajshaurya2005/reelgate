"""Account metadata CRUD repository backed by DatabaseConnection."""

from __future__ import annotations

import sqlite3
from typing import Any

from sidecar.db.connection import DatabaseConnection
from sidecar.db.models import VALID_ACCOUNT_STATUSES, VALID_POSTING_MODES, row_to_account
from sidecar.security import SidecarError, redact_text, utc_now_iso, utc_today_date

_UPDATABLE_ACCOUNT_FIELDS = frozenset(
    {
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
)


class AccountsRepository:
    def __init__(self, db: DatabaseConnection) -> None:
        self._db = db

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
        with self._db.lock:
            self._db.begin_immediate()
            try:
                self._db.conn.execute(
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
                self._db.conn.execute(
                    """
                    INSERT INTO rate_limits (
                        account_id, cooldown_until, daily_window_date,
                        daily_count, consecutive_failures, last_post_at, updated_at
                    ) VALUES (?, NULL, ?, 0, 0, NULL, ?)
                    """,
                    (account_id, today, now),
                )
                self._db.insert_audit(
                    actor="user",
                    event_type="account_created",
                    account_id=account_id,
                    details={"posting_mode": posting_mode, "daily_cap": int(daily_cap)},
                )
                self._db.conn.execute("COMMIT")
            except sqlite3.IntegrityError as exc:
                self._db.conn.execute("ROLLBACK")
                raise SidecarError(
                    "ACCOUNT_EXISTS",
                    f"Account {account_id} already exists.",
                    http_status=409,
                ) from exc
            except Exception:
                self._db.conn.execute("ROLLBACK")
                raise
        account = self.get_account(account_id)
        assert account is not None
        return account

    def get_account(self, account_id: str) -> dict[str, Any] | None:
        with self._db.lock:
            row = self._db.conn.execute(
                """
                SELECT a.*, r.cooldown_until, r.daily_window_date, r.daily_count
                FROM accounts_meta a
                LEFT JOIN rate_limits r ON r.account_id = a.account_id
                WHERE a.account_id = ?
                """,
                (account_id,),
            ).fetchone()
        return row_to_account(row) if row is not None else None

    def list_accounts(self) -> list[dict[str, Any]]:
        with self._db.lock:
            rows = self._db.conn.execute(
                """
                SELECT a.*, r.cooldown_until, r.daily_window_date, r.daily_count
                FROM accounts_meta a
                LEFT JOIN rate_limits r ON r.account_id = a.account_id
                ORDER BY a.created_at ASC
                """
            ).fetchall()
        return [row_to_account(row) for row in rows]

    def update_account(self, account_id: str, **fields: Any) -> dict[str, Any] | None:
        updates: dict[str, Any] = {
            k: v for k, v in fields.items() if k in _UPDATABLE_ACCOUNT_FIELDS
        }
        if "posting_mode" in updates and updates["posting_mode"] not in VALID_POSTING_MODES:
            raise SidecarError(
                "INVALID_REQUEST", f"Invalid posting_mode: {updates['posting_mode']}"
            )
        if "status" in updates and updates["status"] not in VALID_ACCOUNT_STATUSES:
            raise SidecarError("INVALID_REQUEST", f"Invalid status: {updates['status']}")
        if "cooldown_minutes" in updates and int(updates["cooldown_minutes"]) < 0:
            raise SidecarError("INVALID_REQUEST", "cooldown_minutes must be >= 0")
        if "daily_cap" in updates and int(updates["daily_cap"]) < 1:
            raise SidecarError("INVALID_REQUEST", "daily_cap must be >= 1")
        if "last_error" in updates and updates["last_error"] is not None:
            updates["last_error"] = redact_text(str(updates["last_error"]))

        with self._db.lock:
            self._db.begin_immediate()
            try:
                exists = self._db.conn.execute(
                    "SELECT 1 FROM accounts_meta WHERE account_id = ?", (account_id,)
                ).fetchone()
                if exists is None:
                    self._db.conn.execute("ROLLBACK")
                    return None
                if updates:
                    updates["updated_at"] = utc_now_iso()
                    assignments = ", ".join(f"{col} = ?" for col in updates)
                    values = [*updates.values(), account_id]
                    self._db.conn.execute(
                        f"UPDATE accounts_meta SET {assignments} WHERE account_id = ?",
                        values,
                    )
                    self._db.insert_audit(
                        actor="user",
                        event_type="account_updated",
                        account_id=account_id,
                        details={"fields": sorted(updates.keys())},
                    )
                self._db.conn.execute("COMMIT")
            except Exception:
                self._db.conn.execute("ROLLBACK")
                raise
        return self.get_account(account_id)

    def delete_account(self, account_id: str) -> tuple[bool, list[str]]:
        cancelled_ids: list[str] = []
        with self._db.lock:
            self._db.begin_immediate()
            try:
                exists = self._db.conn.execute(
                    "SELECT 1 FROM accounts_meta WHERE account_id = ?", (account_id,)
                ).fetchone()
                if exists is None:
                    self._db.conn.execute("ROLLBACK")
                    return False, []
                rows = self._db.conn.execute(
                    """
                    SELECT job_id FROM jobs
                    WHERE account_id = ?
                      AND status IN ('queued', 'downloading', 'transcoding', 'awaiting_approval')
                    """,
                    (account_id,),
                ).fetchall()
                cancelled_ids = [r["job_id"] for r in rows]
                self._db.conn.execute(
                    "DELETE FROM accounts_meta WHERE account_id = ?", (account_id,)
                )
                self._db.insert_audit(
                    actor="user",
                    event_type="account_deleted",
                    account_id=account_id,
                    details={"cancelled_jobs": len(cancelled_ids)},
                )
                self._db.conn.execute("COMMIT")
            except Exception:
                self._db.conn.execute("ROLLBACK")
                raise
        return True, cancelled_ids
