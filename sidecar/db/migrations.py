"""Idempotent SQLite schema migrations for existing reelgate databases."""

from __future__ import annotations

import sqlite3


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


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


def _ensure_clip_aware_dedup_index(conn: sqlite3.Connection) -> None:
    index_sql = _get_index_sql(conn, "idx_jobs_active_dedup")
    if index_sql is None or "clip_start_sec" not in index_sql:
        conn.execute("DROP INDEX IF EXISTS idx_jobs_active_dedup")
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_active_dedup
                ON jobs(account_id, video_id, COALESCE(clip_start_sec, -1.0), COALESCE(clip_end_sec, -1.0))
                WHERE force_repost = 0 AND status NOT IN ('failed', 'rejected', 'cancelled')
            """
        )


def run_migrations(conn: sqlite3.Connection) -> None:
    if not _table_exists(conn, "jobs"):
        return
    cols = _get_table_columns(conn, "jobs")
    _ensure_clip_columns(conn, cols)
    _ensure_reframe_mode_column(conn, cols)
    _ensure_clip_aware_dedup_index(conn)
