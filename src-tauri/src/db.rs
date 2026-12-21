use crate::models::{AccountMeta, InternalJob, JobsPage};
use chrono::Utc;
use rusqlite::{params, Connection, OpenFlags, OptionalExtension};
use std::path::Path;
use thiserror::Error;

#[derive(Debug, Error)]
pub enum DbError {
    #[error("sqlite error: {0}")]
    Sqlite(#[from] rusqlite::Error),
    #[error("invalid database path")]
    InvalidPath,
}

fn build_ro_uri(db_path: &Path) -> Result<String, DbError> {
    let raw = db_path.to_str().ok_or(DbError::InvalidPath)?;
    let mut encoded = String::with_capacity(raw.len() + 16);
    for byte in raw.bytes() {
        match byte {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' | b'/' => {
                encoded.push(byte as char);
            }
            _ => {
                encoded.push_str(&format!("%{:02X}", byte));
            }
        }
    }
    Ok(format!("file:{}?mode=ro", encoded))
}

fn open_read_only(db_path: &Path) -> Result<Connection, DbError> {
    let uri = build_ro_uri(db_path)?;
    let conn = Connection::open_with_flags(
        &uri,
        OpenFlags::SQLITE_OPEN_READ_ONLY
            | OpenFlags::SQLITE_OPEN_URI
            | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )?;
    conn.busy_timeout(std::time::Duration::from_secs(3))?;
    Ok(conn)
}

/// Read-only accounts list matching `docs/CONTRACT.md` Section 6.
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
    let warnings_json: String = row.get(12)?;
    let warnings: Vec<String> = serde_json::from_str(&warnings_json).unwrap_or_default();
    let force_repost_int: i64 = row.get(8)?;
    let approval_required_int: i64 = row.get(9)?;
    Ok(InternalJob {
        job_id: row.get(0)?,
        account_id: row.get(1)?,
        idempotency_key: row.get(2)?,
        video_id: row.get(3)?,
        canonical_url: row.get(4)?,
        title: row.get(5)?,
        caption: row.get(6)?,
        cover_timestamp_sec: row.get(7)?,
        force_repost: force_repost_int != 0,
        approval_required: approval_required_int != 0,
        status: row.get(10)?,
        progress_pct: row.get(11)?,
        warnings,
        local_video_path: row.get(13)?,
        local_cover_path: row.get(14)?,
        ig_media_id: row.get(15)?,
        ig_permalink: row.get(16)?,
        error_code: row.get(17)?,
        error_message: row.get(18)?,
        created_at: row.get(19)?,
        updated_at: row.get(20)?,
    })
}

/// Read-only jobs list with optional filters matching `docs/CONTRACT.md` Section 6.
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
            title, caption, cover_timestamp_sec, force_repost, approval_required,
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

/// Read-only single job fetch matching `docs/CONTRACT.md` Section 6.
pub fn get_job(db_path: &Path, job_id: &str) -> Result<Option<InternalJob>, DbError> {
    if !db_path.exists() {
        return Ok(None);
    }
    let conn = open_read_only(db_path)?;
    let mut stmt = conn.prepare(
        "SELECT
            job_id, account_id, idempotency_key, video_id, canonical_url,
            title, caption, cover_timestamp_sec, force_repost, approval_required,
            status, progress_pct, warnings_json, local_video_path, local_cover_path,
            ig_media_id, ig_permalink, error_code, error_message, created_at, updated_at
         FROM jobs
         WHERE job_id = ?1",
    )?;
    let job = stmt.query_row(params![job_id], map_job_row).optional()?;
    Ok(job)
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    fn seed_schema(db_path: &Path) {
        let conn = Connection::open(db_path).expect("create test db");
        conn.execute_batch(
            "CREATE TABLE accounts_meta (
                account_id TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                handle TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'needs_auth',
                posting_mode TEXT NOT NULL DEFAULT 'approval_required',
                cooldown_minutes INTEGER NOT NULL DEFAULT 15,
                daily_cap INTEGER NOT NULL DEFAULT 5,
                style_hint TEXT,
                last_login_at TEXT,
                last_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE rate_limits (
                account_id TEXT PRIMARY KEY,
                cooldown_until TEXT,
                daily_window_date TEXT NOT NULL,
                daily_count INTEGER NOT NULL DEFAULT 0,
                consecutive_failures INTEGER NOT NULL DEFAULT 0,
                last_post_at TEXT,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE jobs (
                job_id TEXT PRIMARY KEY,
                account_id TEXT NOT NULL,
                idempotency_key TEXT NOT NULL UNIQUE,
                request_hash TEXT NOT NULL,
                video_id TEXT NOT NULL,
                canonical_url TEXT NOT NULL,
                title TEXT,
                caption TEXT NOT NULL,
                cover_timestamp_sec REAL,
                force_repost INTEGER NOT NULL DEFAULT 0,
                approval_required INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL,
                progress_pct INTEGER NOT NULL DEFAULT 0,
                warnings_json TEXT NOT NULL DEFAULT '[]',
                local_video_path TEXT,
                local_cover_path TEXT,
                ig_media_id TEXT,
                ig_permalink TEXT,
                error_code TEXT,
                error_message TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );",
        )
        .expect("seed schema");

        let today = Utc::now().format("%Y-%m-%d").to_string();
        conn.execute(
            "INSERT INTO accounts_meta VALUES ('acc_1','Main','@main','ready','approval_required',15,5,'minimal',NULL,NULL,'2026-01-01T00:00:00Z','2026-01-01T00:00:00Z')",
            [],
        )
        .unwrap();
        conn.execute(
            "INSERT INTO rate_limits VALUES ('acc_1',NULL,?1,2,0,NULL,'2026-01-01T00:00:00Z')",
            params![today],
        )
        .unwrap();
        conn.execute(
            "INSERT INTO jobs VALUES ('job_1','acc_1','idem-1','hash1','dQw4w9WgXcQ','https://www.youtube.com/watch?v=dQw4w9WgXcQ','Demo','Hello #reels',1.5,0,1,'awaiting_approval',60,'[\"landscape_aspect\"]','/tmp/reel.mp4','/tmp/cover.jpg',NULL,NULL,NULL,NULL,'2026-01-01T12:00:00Z','2026-01-01T12:01:00Z')",
            [],
        )
        .unwrap();
    }

    #[test]
    fn reads_schema_read_only_even_with_spaces_in_path() {
        let dir = tempdir().unwrap();
        let nested = dir.path().join("Application Support");
        std::fs::create_dir_all(&nested).unwrap();
        let db_path = nested.join("jobs.db");
        seed_schema(&db_path);

        let accounts = list_accounts(&db_path).unwrap();
        assert_eq!(accounts.len(), 1);
        assert_eq!(accounts[0].account_id, "acc_1");
        assert_eq!(accounts[0].daily_used, 2);
        assert_eq!(accounts[0].daily_remaining, 3);

        let page = list_jobs(&db_path, Some("acc_1"), Some("awaiting_approval"), 50, 0).unwrap();
        assert_eq!(page.total, 1);
        assert_eq!(page.jobs[0].warnings, vec!["landscape_aspect"]);
        assert_eq!(page.jobs[0].cover_timestamp_sec, Some(1.5));

        let single = get_job(&db_path, "job_1").unwrap().unwrap();
        assert_eq!(single.job_id, "job_1");
        assert!(get_job(&db_path, "missing").unwrap().is_none());

        // Ensure connection truly enforces read-only mode
        let ro = open_read_only(&db_path).unwrap();
        let res = ro.execute("DELETE FROM jobs WHERE job_id = 'job_1'", []);
        assert!(res.is_err());
    }

    #[test]
    fn missing_db_returns_empty() {
        let dir = tempdir().unwrap();
        let db_path = dir.path().join("does-not-exist.db");
        assert!(list_accounts(&db_path).unwrap().is_empty());
        assert_eq!(list_jobs(&db_path, None, None, 10, 0).unwrap().total, 0);
        assert!(get_job(&db_path, "job_1").unwrap().is_none());
    }
}
