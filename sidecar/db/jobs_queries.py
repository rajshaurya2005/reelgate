"""Read-only job queries backed by DatabaseConnection."""

from __future__ import annotations

from typing import Any

from sidecar.db.connection import DatabaseConnection
from sidecar.db.models import VALID_JOB_STATUSES, to_internal_job
from sidecar.security import SidecarError


class JobsQueryRepository:
    def __init__(self, db: DatabaseConnection) -> None:
        self._db = db

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._db.lock:
            row = self._db.conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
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
        with self._db.lock:
            total_row = self._db.conn.execute(
                f"SELECT COUNT(*) AS cnt FROM jobs {clause}", params
            ).fetchone()
            total = int(total_row["cnt"]) if total_row is not None else 0
            rows = self._db.conn.execute(
                f"SELECT * FROM jobs {clause} ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                [*params, safe_limit, safe_offset],
            ).fetchall()
        return [to_internal_job(r) for r in rows], total

    def list_posted_accounts_for_video(self, video_id: str) -> list[str]:
        with self._db.lock:
            rows = self._db.conn.execute(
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
        with self._db.lock:
            rows = self._db.conn.execute(
                """
                SELECT job_id FROM jobs
                WHERE status IN (
                    'queued', 'downloading', 'transcoding',
                    'awaiting_approval', 'scheduled', 'uploading'
                )
                """
            ).fetchall()
        return {r["job_id"] for r in rows}

    def list_in_flight_jobs(self) -> list[dict[str, Any]]:
        with self._db.lock:
            rows = self._db.conn.execute(
                """
                SELECT * FROM jobs
                WHERE status IN (
                    'queued', 'downloading', 'transcoding',
                    'awaiting_approval', 'scheduled', 'uploading'
                )
                ORDER BY created_at ASC
                """
            ).fetchall()
        return [to_internal_job(r) for r in rows]

    def list_due_scheduled_jobs(self, now_iso: str) -> list[dict[str, Any]]:
        with self._db.lock:
            rows = self._db.conn.execute(
                """
                SELECT * FROM jobs
                WHERE status = 'scheduled'
                  AND scheduled_for IS NOT NULL
                  AND scheduled_for <= ?
                ORDER BY scheduled_for ASC
                """,
                (now_iso,),
            ).fetchall()
        return [to_internal_job(r) for r in rows]

    def count_active_jobs(self) -> int:
        with self._db.lock:
            row = self._db.conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM jobs
                WHERE status IN ('queued', 'downloading', 'transcoding', 'uploading')
                """
            ).fetchone()
        return int(row["cnt"]) if row is not None else 0
