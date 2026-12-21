use crate::models::{YtDlpUpdateCheck, YtDlpUpdateResult};
use rand::RngCore;
use reqwest::Client;
use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::fs::{self, File};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::Command;
use subtle::ConstantTimeEq;
use thiserror::Error;

const GITHUB_LATEST_API: &str = "https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest";
const YTDLP_ASSET_NAME: &str = "yt-dlp_macos";
const SHA256_SUMS_NAME: &str = "SHA2-256SUMS";

#[derive(Debug, Error)]
pub enum UpdaterError {
    #[error("network error: {0}")]
    Http(#[from] reqwest::Error),
    #[error("io error: {0}")]
    Io(#[from] std::io::Error),
    #[error("missing release asset: {0}")]
    MissingAsset(String),
    #[error("checksum entry missing for {0}")]
    MissingChecksum(String),
    #[error("SHA-256 verification failed (expected {expected}, got {actual})")]
    ChecksumMismatch { expected: String, actual: String },
    #[error("invalid checksum format")]
    InvalidChecksumFormat,
}

#[derive(Debug, Deserialize)]
struct GithubAsset {
    name: String,
    browser_download_url: String,
}

#[derive(Debug, Deserialize)]
struct GithubRelease {
    tag_name: String,
    assets: Vec<GithubAsset>,
}

/// Parses a `SHA2-256SUMS` file and extracts the hex digest for `filename`.
pub fn parse_sha256_sums(contents: &str, filename: &str) -> Option<String> {
    for line in contents.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() || trimmed.starts_with('#') {
            continue;
        }
        let mut parts = trimmed.split_whitespace();
        let hash = parts.next()?;
        let name = parts.next()?;
        // Handle binary marker `*filename`
        let clean_name = name.trim_start_matches('*');
        if clean_name == filename && hash.len() == 64 && hash.bytes().all(|b| b.is_ascii_hexdigit()) {
            return Some(hash.to_ascii_lowercase());
        }
    }
    None
}

/// Computes SHA-256 of `bytes` and constant-time compares it against `expected_hex`.
pub fn verify_sha256(bytes: &[u8], expected_hex: &str) -> Result<String, UpdaterError> {
    let expected_norm = expected_hex.trim().to_ascii_lowercase();
    let expected_bytes = hex::decode(&expected_norm).map_err(|_| UpdaterError::InvalidChecksumFormat)?;
    if expected_bytes.len() != 32 {
        return Err(UpdaterError::InvalidChecksumFormat);
    }

    let actual_bytes = Sha256::digest(bytes);
    let actual_hex = hex::encode(actual_bytes);
    if actual_bytes.as_slice().ct_eq(&expected_bytes).unwrap_u8() != 1 {
        return Err(UpdaterError::ChecksumMismatch {
            expected: expected_norm,
            actual: actual_hex,
        });
    }
    Ok(actual_hex)
}

/// Atomically writes `bytes` to `target_path` with mode `0755` via temp file -> fsync -> rename.
pub fn atomic_install_binary(target_path: &Path, bytes: &[u8]) -> Result<(), UpdaterError> {
    let parent = target_path.parent().unwrap_or_else(|| Path::new("."));
    fs::create_dir_all(parent)?;

    let mut suffix = [0u8; 6];
    rand::thread_rng().fill_bytes(&mut suffix);
    let tmp_name = format!(
        ".{}.tmp.{}.{}",
        target_path
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("yt-dlp"),
        std::process::id(),
        hex::encode(suffix)
    );
    let tmp_path: PathBuf = parent.join(tmp_name);

    let write_res = (|| -> Result<(), std::io::Error> {
        let mut f = File::create(&tmp_path)?;
        f.write_all(bytes)?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            f.set_permissions(fs::Permissions::from_mode(0o755))?;
        }
        f.sync_all()?;
        drop(f);
        fs::rename(&tmp_path, target_path)?;
        if let Ok(dir) = File::open(parent) {
            let _ = dir.sync_all();
        }
        Ok(())
    })();

    if let Err(err) = write_res {
        let _ = fs::remove_file(&tmp_path);
        return Err(UpdaterError::Io(err));
    }
    Ok(())
}

pub fn probe_ytdlp_version(ytdlp_path: &Path) -> Option<String> {
    let output = Command::new(ytdlp_path).arg("--version").output().ok()?;
    if !output.status.success() {
        return None;
    }
    let ver = String::from_utf8_lossy(&output.stdout).trim().to_string();
    if ver.is_empty() {
        None
    } else {
        Some(ver)
    }
}

pub fn normalize_version(ver: &str) -> &str {
    ver.trim().trim_start_matches('v')
}

pub fn is_newer_version(current: Option<&str>, latest: &str) -> bool {
    match current {
        None => true,
        Some(cur) => normalize_version(cur) != normalize_version(latest),
    }
}

fn http_client() -> Result<Client, UpdaterError> {
    Ok(Client::builder()
        .user_agent("insta-agent-desktop/0.1.0")
        .timeout(std::time::Duration::from_secs(120))
        .build()?)
}

pub async fn check_ytdlp_update(current_ytdlp_path: &Path) -> Result<YtDlpUpdateCheck, UpdaterError> {
    let current_version = probe_ytdlp_version(current_ytdlp_path);
    let client = http_client()?;
    let release: GithubRelease = client
        .get(GITHUB_LATEST_API)
        .send()
        .await?
        .error_for_status()?
        .json()
        .await?;

    let latest = normalize_version(&release.tag_name).to_string();
    let update_available = is_newer_version(current_version.as_deref(), &latest);
    Ok(YtDlpUpdateCheck {
        current_version,
        latest_version: Some(latest),
        update_available,
    })
}

pub async fn update_ytdlp(data_dir: &Path) -> Result<(PathBuf, YtDlpUpdateResult), UpdaterError> {
    let client = http_client()?;
    let release: GithubRelease = client
        .get(GITHUB_LATEST_API)
        .send()
        .await?
        .error_for_status()?
        .json()
        .await?;

    let asset = release
        .assets
        .iter()
        .find(|a| a.name == YTDLP_ASSET_NAME)
        .ok_or_else(|| UpdaterError::MissingAsset(YTDLP_ASSET_NAME.to_string()))?;

    let sums_asset = release
        .assets
        .iter()
        .find(|a| a.name == SHA256_SUMS_NAME)
        .ok_or_else(|| UpdaterError::MissingAsset(SHA256_SUMS_NAME.to_string()))?;

    let sums_text = client
        .get(&sums_asset.browser_download_url)
        .send()
        .await?
        .error_for_status()?
        .text()
        .await?;

    let expected_hash = parse_sha256_sums(&sums_text, YTDLP_ASSET_NAME)
        .ok_or_else(|| UpdaterError::MissingChecksum(YTDLP_ASSET_NAME.to_string()))?;

    let binary_bytes = client
        .get(&asset.browser_download_url)
        .send()
        .await?
        .error_for_status()?
        .bytes()
        .await?;

    let verified_hash = verify_sha256(&binary_bytes, &expected_hash)?;
    let target_path = data_dir.join("bin").join("yt-dlp");
    atomic_install_binary(&target_path, &binary_bytes)?;

    let version = normalize_version(&release.tag_name).to_string();
    Ok((
        target_path,
        YtDlpUpdateResult {
            updated: true,
            version,
            sha256: verified_hash,
        },
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn parses_sha256_sums_with_and_without_star() {
        let content = "\
# comment
1111111111111111111111111111111111111111111111111111111111111111  yt-dlp
aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa *yt-dlp_macos
";
        assert_eq!(
            parse_sha256_sums(content, "yt-dlp_macos").as_deref(),
            Some("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
        );
        assert_eq!(parse_sha256_sums(content, "missing"), None);
    }

    #[test]
    fn verifies_sha256_and_rejects_tampering() {
        let payload = b"hello yt-dlp";
        let expected = hex::encode(Sha256::digest(payload));
        assert_eq!(verify_sha256(payload, &expected).unwrap(), expected);

        let err = verify_sha256(b"tampered", &expected).unwrap_err();
        assert!(matches!(err, UpdaterError::ChecksumMismatch { .. }));
    }

    #[test]
    fn atomic_install_sets_executable_mode() {
        let dir = tempdir().unwrap();
        let target = dir.path().join("bin").join("yt-dlp");
        atomic_install_binary(&target, b"#!/bin/sh\necho 2026.01.01\n").unwrap();
        assert!(target.exists());
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = fs::metadata(&target).unwrap().permissions().mode() & 0o777;
            assert_eq!(mode, 0o755);
        }
    }
}
