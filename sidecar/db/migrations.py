"""Idempotent SQLite schema migrations for existing reelgate databases."""

from __future__ import annotations

import sqlite3

_JOBS_NEW_TABLE_SQL = """
CREATE TABLE jobs_new (
    job_id               TEXT PRIMARY KEY,
    account_id           TEXT NOT NULL REFERENCES accounts_meta(account_id) ON DELETE CASCADE,
    idempotency_key      TEXT NOT NULL UNIQUE,
    request_hash         TEXT NOT NULL,
    video_id             TEXT NOT NULL,
    canonical_url        TEXT NOT NULL,
    title                TEXT,
    caption              TEXT NOT NULL,
    cover_timestamp_sec  REAL,
    clip_start_sec       REAL,
    clip_end_sec         REAL,
    reframe_mode         TEXT NOT NULL DEFAULT 'original'
                         CHECK (reframe_mode IN ('original', 'center_crop', 'blur_pad')),
    scheduled_for        TEXT,
    force_repost         INTEGER NOT NULL DEFAULT 0 CHECK (force_repost IN (0, 1)),
    approval_required    INTEGER NOT NULL DEFAULT 1 CHECK (approval_required IN (0, 1)),
    status               TEXT NOT NULL
                         CHECK (status IN (
                             'queued', 'downloading', 'transcoding',
                             'awaiting_approval', 'scheduled', 'uploading',
                             'succeeded', 'failed', 'rejected', 'cancelled'
                         )),
    progress_pct         INTEGER NOT NULL DEFAULT 0 CHECK (progress_pct BETWEEN 0 AND 100),
    warnings_json        TEXT NOT NULL DEFAULT '[]',
    local_video_path     TEXT,
    local_cover_path     TEXT,
    ig_media_id          TEXT,
    ig_permalink         TEXT,
    error_code           TEXT,
    error_message        TEXT,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
)
"""

_SHARED_JOB_COLUMNS = (
    "job_id, account_id, idempotency_key, request_hash, video_id, canonical_url, "
    "title, caption, cover_timestamp_sec, clip_start_sec, clip_end_sec, reframe_mode, "
    "force_repost, approval_required, status, progress_pct, warnings_json, "
    "local_video_path, local_cover_path, ig_media_id, ig_permalink, "
    "error_code, error_message, created_at, updated_at"
)


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _get_table_sql(conn: sqlite3.Connection, table_name: str) -> str | None:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return str(row[0]) if row is not None and row[0] is not None else None


def _get_table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {str(row[1]) for row in rows}


def _get_index_sql(conn: sqlite3.Connection, index_name: str) -> str | None:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = ?",
        (index_name,),
    ).fetchone()
    return str(row[0]) if row is not None and row[0] is not None else None


def _ensure_clip_columns(conn: sqlite3.Connection, cols: set[str]) -> None:
    if "clip_start_sec" not in cols:
        conn.execute("ALTER TABLE jobs ADD COLUMN clip_start_sec REAL")
    if "clip_end_sec" not in cols:
        conn.execute("ALTER TABLE jobs ADD COLUMN clip_end_sec REAL")


def _ensure_reframe_mode_column(conn: sqlite3.Connection, cols: set[str]) -> None:
    if "reframe_mode" not in cols:
        conn.execute("ALTER TABLE jobs ADD COLUMN reframe_mode TEXT NOT NULL DEFAULT 'original'")


def _recreate_job_indexes(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_active_dedup
            ON jobs(account_id, video_id, COALESCE(clip_start_sec, -1.0), COALESCE(clip_end_sec, -1.0))
            WHERE force_repost = 0 AND status NOT IN ('failed', 'rejected', 'cancelled')
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_jobs_account_status_created
            ON jobs(account_id, status, created_at DESC)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_jobs_status_created
            ON jobs(status, created_at DESC)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_jobs_scheduled_due
            ON jobs(scheduled_for ASC) WHERE status = 'scheduled'
        """
    )


def _rebuild_jobs_for_scheduled_status(conn: sqlite3.Connection) -> None:
    table_sql = _get_table_sql(conn, "jobs") or ""
    cols = _get_table_columns(conn, "jobs")
    if "'scheduled'" in table_sql:
        if "scheduled_for" not in cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN scheduled_for TEXT")
        return

    scheduled_expr = "scheduled_for" if "scheduled_for" in cols else "NULL"
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DROP TABLE IF EXISTS jobs_new")
            conn.execute(_JOBS_NEW_TABLE_SQL)
            conn.execute(
                f"INSERT INTO jobs_new ({_SHARED_JOB_COLUMNS}, scheduled_for) "
                f"SELECT {_SHARED_JOB_COLUMNS}, {scheduled_expr} FROM jobs"
            )
            conn.execute("DROP TABLE jobs")
            conn.execute("ALTER TABLE jobs_new RENAME TO jobs")
            _recreate_job_indexes(conn)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


def _ensure_clip_aware_dedup_index(conn: sqlite3.Connection) -> None:
    index_sql = _get_index_sql(conn, "idx_jobs_active_dedup")
    if index_sql is None or "clip_start_sec" not in index_sql:
        conn.execute("DROP INDEX IF EXISTS idx_jobs_active_dedup")
        _recreate_job_indexes(conn)


def run_migrations(conn: sqlite3.Connection) -> None:
    if not _table_exists(conn, "jobs"):
        return
    cols = _get_table_columns(conn, "jobs")
    _ensure_clip_columns(conn, cols)
    _ensure_reframe_mode_column(conn, cols)
    _rebuild_jobs_for_scheduled_status(conn)
    _ensure_clip_aware_dedup_index(conn)
