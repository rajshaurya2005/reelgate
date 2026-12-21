mod queries;
#[cfg(test)]
mod tests;

pub use queries::{get_job, list_accounts, list_jobs};

use rusqlite::{Connection, OpenFlags};
use std::path::Path;
use thiserror::Error;

#[derive(Debug, Error)]
pub enum DbError {
    #[error("sqlite error: {0}")]
    Sqlite(#[from] rusqlite::Error),
    #[error("invalid database path")]
    InvalidPath,
}

pub(crate) fn build_ro_uri(db_path: &Path) -> Result<String, DbError> {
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

pub(crate) fn open_read_only(db_path: &Path) -> Result<Connection, DbError> {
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
