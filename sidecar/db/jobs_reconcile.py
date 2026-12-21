"""Startup reconciliation for jobs interrupted during download or transcoding."""

from __future__ import annotations

from typing import Any

from sidecar.db.connection import DatabaseConnection
from sidecar.db.models import to_internal_job
from sidecar.security import utc_now_iso


def reconcile_interrupted_jobs(db: DatabaseConnection) -> list[dict[str, Any]]:
    now = utc_now_iso()
    updated: list[dict[str, Any]] = []
    with db.lock:
        db.begin_immediate()
        try:
            rows = db.conn.execute(
                "SELECT * FROM jobs WHERE status IN ('downloading', 'transcoding')"
            ).fetchall()
            for row in rows:
                db.conn.execute(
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
                db.insert_audit(
                    actor="system",
                    event_type="job_interrupted_by_restart",
                    account_id=row["account_id"],
                    job_id=row["job_id"],
                    details={"previous_status": row["status"]},
                )
                new_row = db.conn.execute(
                    "SELECT * FROM jobs WHERE job_id = ?", (row["job_id"],)
                ).fetchone()
                if new_row is not None:
                    updated.append(to_internal_job(new_row))
            db.conn.execute("COMMIT")
        except Exception:
            db.conn.execute("ROLLBACK")
            raise
    return updated
