CREATE TABLE IF NOT EXISTS accounts_meta (
    account_id        TEXT PRIMARY KEY,
    label             TEXT NOT NULL,
    handle            TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'needs_auth'
                      CHECK (status IN ('ready', 'needs_auth', 'challenge_required', 'rate_limited', 'disabled')),
    posting_mode      TEXT NOT NULL DEFAULT 'approval_required'
                      CHECK (posting_mode IN ('approval_required', 'auto_post')),
    cooldown_minutes  INTEGER NOT NULL DEFAULT 15 CHECK (cooldown_minutes >= 0),
    daily_cap         INTEGER NOT NULL DEFAULT 5 CHECK (daily_cap >= 1),
    style_hint        TEXT,
    last_login_at     TEXT,
    last_error        TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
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
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_active_dedup
    ON jobs(account_id, video_id, COALESCE(clip_start_sec, -1.0), COALESCE(clip_end_sec, -1.0))
    WHERE force_repost = 0 AND status NOT IN ('failed', 'rejected', 'cancelled');

CREATE INDEX IF NOT EXISTS idx_jobs_account_status_created
    ON jobs(account_id, status, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_jobs_status_created
    ON jobs(status, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_jobs_scheduled_due
    ON jobs(scheduled_for ASC) WHERE status = 'scheduled';

CREATE TABLE IF NOT EXISTS rate_limits (
    account_id           TEXT PRIMARY KEY REFERENCES accounts_meta(account_id) ON DELETE CASCADE,
    cooldown_until       TEXT,
    daily_window_date    TEXT NOT NULL,
    daily_count          INTEGER NOT NULL DEFAULT 0 CHECK (daily_count >= 0),
    consecutive_failures INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_failures >= 0),
    last_post_at         TEXT,
    updated_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    actor       TEXT NOT NULL,
    event_type  TEXT NOT NULL,
    account_id  TEXT,
    job_id      TEXT,
    details_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_audit_log_ts
    ON audit_log(ts DESC);

CREATE INDEX IF NOT EXISTS idx_audit_log_job_id
    ON audit_log(job_id) WHERE job_id IS NOT NULL;
