use super::*;
use chrono::Utc;
use rusqlite::params;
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
            clip_start_sec REAL,
            clip_end_sec REAL,
            reframe_mode TEXT NOT NULL DEFAULT 'original',
            scheduled_for TEXT,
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
        "INSERT INTO jobs VALUES ('job_1','acc_1','idem-1','hash1','dQw4w9WgXcQ','https://www.youtube.com/watch?v=dQw4w9WgXcQ','Demo','Hello #reels',1.5,15.0,45.0,'blur_pad','2026-01-02T12:00:00Z',0,1,'awaiting_approval',60,'[\"landscape_aspect\"]','/tmp/reel.mp4','/tmp/cover.jpg',NULL,NULL,NULL,NULL,'2026-01-01T12:00:00Z','2026-01-01T12:01:00Z')",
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
    assert_eq!(page.jobs[0].clip_start_sec, Some(15.0));
    assert_eq!(page.jobs[0].clip_end_sec, Some(45.0));
    assert_eq!(page.jobs[0].reframe_mode, "blur_pad");
    assert_eq!(
        page.jobs[0].scheduled_for.as_deref(),
        Some("2026-01-02T12:00:00Z")
    );

    let single = get_job(&db_path, "job_1").unwrap().unwrap();
    assert_eq!(single.job_id, "job_1");
    assert!(get_job(&db_path, "missing").unwrap().is_none());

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
