use super::{open_read_only, DbError};
use crate::models::{AccountMeta, InternalJob, JobsPage};
use chrono::Utc;
use rusqlite::{params, OptionalExtension};
use std::path::Path;

pub fn list_accounts(db_path: &Path) -> Result<Vec<AccountMeta>, DbError> {
    if !db_path.exists() {
        return Ok(Vec::new());
    }
    let conn = open_read_only(db_path)?;
    let today = Utc::now().format("%Y-%m-%d").to_string();

    let mut stmt = conn.prepare(
        "SELECT
            a.account_id,
            a.label,
            a.handle,
            a.status,
            a.posting_mode,
            a.cooldown_minutes,
            a.daily_cap,
            COALESCE(CASE WHEN r.daily_window_date = ?1 THEN r.daily_count ELSE 0 END, 0) AS daily_used,
            r.cooldown_until,
            a.style_hint,
            a.last_login_at,
            a.last_error,
            a.created_at,
            a.updated_at
         FROM accounts_meta a
         LEFT JOIN rate_limits r ON r.account_id = a.account_id
         ORDER BY a.created_at ASC",
    )?;

    let rows = stmt.query_map(params![today], |row| {
        let daily_cap: i64 = row.get(6)?;
        let daily_used: i64 = row.get(7)?;
        Ok(AccountMeta {
            account_id: row.get(0)?,
            label: row.get(1)?,
            handle: row.get(2)?,
            status: row.get(3)?,
            posting_mode: row.get(4)?,
            cooldown_minutes: row.get(5)?,
            daily_cap,
            daily_used,
            daily_remaining: (daily_cap - daily_used).max(0),
            cooldown_until: row.get(8)?,
            style_hint: row.get(9)?,
            last_login_at: row.get(10)?,
            last_error: row.get(11)?,
            created_at: row.get(12)?,
            updated_at: row.get(13)?,
        })
    })?;

    let mut out = Vec::new();
    for item in rows {
        out.push(item?);
    }
    Ok(out)
}

fn map_job_row(row: &rusqlite::Row<'_>) -> rusqlite::Result<InternalJob> {
    let warnings_json: String = row.get(16)?;
    let warnings: Vec<String> = serde_json::from_str(&warnings_json).unwrap_or_default();
    let force_repost_int: i64 = row.get(12)?;
    let approval_required_int: i64 = row.get(13)?;
    Ok(InternalJob {
        job_id: row.get(0)?,
        account_id: row.get(1)?,
        idempotency_key: row.get(2)?,
        video_id: row.get(3)?,
        canonical_url: row.get(4)?,
        title: row.get(5)?,
        caption: row.get(6)?,
        cover_timestamp_sec: row.get(7)?,
        clip_start_sec: row.get(8)?,
        clip_end_sec: row.get(9)?,
        reframe_mode: row.get(10)?,
        scheduled_for: row.get(11)?,
        force_repost: force_repost_int != 0,
        approval_required: approval_required_int != 0,
        status: row.get(14)?,
        progress_pct: row.get(15)?,
        warnings,
        local_video_path: row.get(17)?,
        local_cover_path: row.get(18)?,
        ig_media_id: row.get(19)?,
        ig_permalink: row.get(20)?,
        error_code: row.get(21)?,
        error_message: row.get(22)?,
        created_at: row.get(23)?,
        updated_at: row.get(24)?,
    })
}

pub fn list_jobs(
    db_path: &Path,
    account_id: Option<&str>,
    status: Option<&str>,
    limit: i64,
    offset: i64,
) -> Result<JobsPage, DbError> {
    if !db_path.exists() {
        return Ok(JobsPage {
            jobs: Vec::new(),
            total: 0,
        });
    }
    let conn = open_read_only(db_path)?;
    let clamped_limit = limit.clamp(1, 200);
    let clamped_offset = offset.max(0);

    let total: i64 = conn.query_row(
        "SELECT COUNT(*) FROM jobs
         WHERE (?1 IS NULL OR account_id = ?1)
           AND (?2 IS NULL OR status = ?2)",
        params![account_id, status],
        |row| row.get(0),
    )?;

    let mut stmt = conn.prepare(
        "SELECT
            job_id, account_id, idempotency_key, video_id, canonical_url,
            title, caption, cover_timestamp_sec, clip_start_sec, clip_end_sec,
            reframe_mode, scheduled_for, force_repost, approval_required,
            status, progress_pct, warnings_json, local_video_path, local_cover_path,
            ig_media_id, ig_permalink, error_code, error_message, created_at, updated_at
         FROM jobs
         WHERE (?1 IS NULL OR account_id = ?1)
           AND (?2 IS NULL OR status = ?2)
         ORDER BY created_at DESC
         LIMIT ?3 OFFSET ?4",
    )?;

    let rows = stmt.query_map(
        params![account_id, status, clamped_limit, clamped_offset],
        map_job_row,
    )?;

    let mut jobs = Vec::new();
    for item in rows {
        jobs.push(item?);
    }

    Ok(JobsPage { jobs, total })
}

pub fn get_job(db_path: &Path, job_id: &str) -> Result<Option<InternalJob>, DbError> {
    if !db_path.exists() {
        return Ok(None);
    }
    let conn = open_read_only(db_path)?;
    let mut stmt = conn.prepare(
        "SELECT
            job_id, account_id, idempotency_key, video_id, canonical_url,
            title, caption, cover_timestamp_sec, clip_start_sec, clip_end_sec,
            reframe_mode, scheduled_for, force_repost, approval_required,
            status, progress_pct, warnings_json, local_video_path, local_cover_path,
            ig_media_id, ig_permalink, error_code, error_message, created_at, updated_at
         FROM jobs
         WHERE job_id = ?1",
    )?;
    let job = stmt.query_row(params![job_id], map_job_row).optional()?;
    Ok(job)
}
