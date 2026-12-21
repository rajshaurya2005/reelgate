from __future__ import annotations

import sqlite3
from pathlib import Path

from sidecar.db.store import JobStore


def test_table_rebuild_migration_enables_scheduled_status(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_check.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE accounts_meta (
            account_id TEXT PRIMARY KEY, label TEXT NOT NULL, handle TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'needs_auth',
            posting_mode TEXT NOT NULL DEFAULT 'approval_required',
            cooldown_minutes INTEGER NOT NULL DEFAULT 15, daily_cap INTEGER NOT NULL DEFAULT 5,
            style_hint TEXT, last_login_at TEXT, last_error TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE jobs (
            job_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, idempotency_key TEXT NOT NULL UNIQUE,
            request_hash TEXT NOT NULL, video_id TEXT NOT NULL, canonical_url TEXT NOT NULL,
            title TEXT, caption TEXT NOT NULL, cover_timestamp_sec REAL,
            force_repost INTEGER NOT NULL DEFAULT 0, approval_required INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL CHECK (status IN ('queued','downloading','transcoding','awaiting_approval','uploading','succeeded','failed','rejected','cancelled')),
            progress_pct INTEGER NOT NULL DEFAULT 0, warnings_json TEXT NOT NULL DEFAULT '[]',
            local_video_path TEXT, local_cover_path TEXT, ig_media_id TEXT, ig_permalink TEXT,
            error_code TEXT, error_message TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        INSERT INTO accounts_meta VALUES ('acc_1','M','@m','ready','auto_post',0,5,NULL,NULL,NULL,'2026-01-01T00:00:00Z','2026-01-01T00:00:00Z');
        INSERT INTO jobs VALUES ('job_old','acc_1','idem-old','h','dQw4w9WgXcQ','https://www.youtube.com/watch?v=dQw4w9WgXcQ','Old','Cap',NULL,0,1,'succeeded',100,'[]',NULL,NULL,'m1',NULL,NULL,NULL,'2026-01-01T00:00:00Z','2026-01-01T00:00:00Z');
        """
    )
    conn.close()

    store = JobStore(db_path)
    try:
        old = store.get_job("job_old")
        assert old is not None and old["scheduled_for"] is None
        j, _ = store.create_or_dedup_job(
            account_id="acc_1",
            idempotency_key="idem-new-sched",
            video_id="ccccccccccc",
            canonical_url="https://www.youtube.com/watch?v=ccccccccccc",
            caption="New",
            cover_timestamp_sec=None,
            force_repost=False,
            approval_required=False,
            scheduled_for="2027-01-01T00:00:00Z",
        )
        updated = store.update_job(j["job_id"], status="scheduled", progress_pct=70)
        assert updated is not None and updated["status"] == "scheduled"
        due = store.list_due_scheduled_jobs("2027-01-02T00:00:00Z")
        assert [d["job_id"] for d in due] == [j["job_id"]]
    finally:
        store.close()
