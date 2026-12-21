"""Per-account cooldown, daily quota, and upload outcome tracking."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sidecar.db.connection import DatabaseConnection
from sidecar.db.models import format_iso, parse_iso
from sidecar.security import SidecarError, redact_text, utc_now


class RateLimitsRepository:
    def __init__(self, db: DatabaseConnection) -> None:
        self._db = db

    def check_rate_limit(self, account_id: str) -> tuple[bool, int | None]:
        now = utc_now()
        today = now.date().isoformat()
        with self._db.lock:
            row = self._db.conn.execute(
                """
                SELECT a.daily_cap, r.cooldown_until, r.daily_window_date, r.daily_count
                FROM accounts_meta a
                LEFT JOIN rate_limits r ON r.account_id = a.account_id
                WHERE a.account_id = ?
                """,
                (account_id,),
            ).fetchone()
        if row is None:
            raise SidecarError(
                "ACCOUNT_NOT_FOUND", f"Account {account_id} not found.", http_status=404
            )

        cooldown_dt = parse_iso(row["cooldown_until"])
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
        now_iso = format_iso(now)
        today = now.date().isoformat()
        cooldown_until = (
            format_iso(now + timedelta(minutes=cooldown_minutes)) if cooldown_minutes > 0 else None
        )
        with self._db.lock:
            self._db.begin_immediate()
            try:
                row = self._db.conn.execute(
                    "SELECT daily_window_date, daily_count FROM rate_limits WHERE account_id = ?",
                    (account_id,),
                ).fetchone()
                if row is None:
                    self._db.conn.execute(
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
                    self._db.conn.execute(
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
                self._db.conn.execute("COMMIT")
            except Exception:
                self._db.conn.execute("ROLLBACK")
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
        now_iso = format_iso(now)
        today = now.date().isoformat()
        with self._db.lock:
            self._db.begin_immediate()
            try:
                row = self._db.conn.execute(
                    "SELECT cooldown_until, daily_window_date, daily_count, consecutive_failures "
                    "FROM rate_limits WHERE account_id = ?",
                    (account_id,),
                ).fetchone()
                if row is None:
                    failures = 1
                    cd_until = (
                        format_iso(now + timedelta(minutes=cooldown_minutes))
                        if (rate_limited and cooldown_minutes)
                        else None
                    )
                    self._db.conn.execute(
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
                        minutes = (
                            cooldown_minutes
                            if cooldown_minutes is not None
                            else min(120, 15 * failures)
                        )
                        cd_until = format_iso(now + timedelta(minutes=max(1, minutes)))
                    self._db.conn.execute(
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
                    self._db.conn.execute(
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
                    self._db.conn.execute(
                        "UPDATE accounts_meta SET last_error = ?, updated_at = ? "
                        "WHERE account_id = ?",
                        (redact_text(last_error), now_iso, account_id),
                    )
                self._db.conn.execute("COMMIT")
            except Exception:
                self._db.conn.execute("ROLLBACK")
                raise
