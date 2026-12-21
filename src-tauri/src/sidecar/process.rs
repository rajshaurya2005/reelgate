use super::{SidecarError, HEALTH_POLL_INTERVAL_MS, HEALTH_TIMEOUT_SECS};
use crate::models::HealthResponse;
use crate::redact::LogBuffer;
use reqwest::Client;
use std::net::{SocketAddr, TcpListener};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;
use tauri::{AppHandle, Emitter};
use tokio::io::{AsyncBufReadExt, BufReader};
use tokio::process::{ChildStderr, ChildStdout, Command};
use tokio::sync::RwLock;

pub fn is_port_available(port: u16) -> bool {
    if port == 0 {
        return false;
    }
    TcpListener::bind(SocketAddr::from(([127, 0, 0, 1], port))).is_ok()
}

pub fn pick_free_port() -> Result<u16, SidecarError> {
    let listener = TcpListener::bind(SocketAddr::from(([127, 0, 0, 1], 0)))?;
    Ok(listener.local_addr()?.port())
}

pub fn find_binary(name: &str, data_dir: &Path, resource_dir: Option<&Path>) -> PathBuf {
    let data_bin = data_dir.join("bin").join(name);
    if data_bin.exists() {
        return data_bin;
    }
    if let Some(res) = resource_dir {
        let bundled = res.join("bin").join(name);
        if bundled.exists() {
            return bundled;
        }
    }
    let candidates = [
        PathBuf::from("/opt/homebrew/bin").join(name),
        PathBuf::from("/usr/local/bin").join(name),
        PathBuf::from("/usr/bin").join(name),
    ];
    for c in candidates {
        if c.exists() {
            return c;
        }
    }
    if let Ok(path_var) = std::env::var("PATH") {
        for dir in std::env::split_paths(&path_var) {
            let candidate = dir.join(name);
            if candidate.exists() {
                return candidate;
            }
        }
    }
    PathBuf::from(name)
}

fn find_repo_root() -> PathBuf {
    let manifest = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    if let Some(parent) = manifest.parent() {
        if parent.join("sidecar").exists() {
            return parent.to_path_buf();
        }
    }
    std::env::current_dir().unwrap_or(manifest)
}

pub(crate) fn resolve_sidecar_command(resource_dir: Option<&Path>) -> (Command, String) {
    if let Some(res) = resource_dir {
        let bundled = res.join("sidecar").join("reelgate-sidecar");
        if bundled.exists() {
            let desc = bundled.display().to_string();
            return (Command::new(bundled), desc);
        }
    }
    let repo_root = find_repo_root();
    let uv_bin = find_binary("uv", &repo_root, resource_dir);
    let mut cmd = Command::new(&uv_bin);
    cmd.arg("run")
        .arg("--project")
        .arg(repo_root.join("sidecar"))
        .arg("python")
        .arg("-m")
        .arg("sidecar.main")
        .current_dir(&repo_root);
    let desc = format!(
        "{} run --project sidecar python -m sidecar.main",
        uv_bin.display()
    );
    (cmd, desc)
}

pub(crate) fn spawn_stdio_pipes(
    app_handle: Arc<RwLock<Option<AppHandle>>>,
    log_buffer: Arc<LogBuffer>,
    stdout: Option<ChildStdout>,
    stderr: Option<ChildStderr>,
) {
    if let Some(out) = stdout {
        let app_clone = app_handle.clone();
        let buf_clone = log_buffer.clone();
        tokio::spawn(async move {
            let mut lines = BufReader::new(out).lines();
            while let Ok(Some(line)) = lines.next_line().await {
                let entry = buf_clone.push_host("INFO", "sidecar.stdout", line);
                if let Some(app) = app_clone.read().await.as_ref() {
                    let _ = app.emit("log:line", &entry);
                }
            }
        });
    }
    if let Some(err_stream) = stderr {
        tokio::spawn(async move {
            let mut lines = BufReader::new(err_stream).lines();
            while let Ok(Some(line)) = lines.next_line().await {
                let entry = log_buffer.push_host("WARNING", "sidecar.stderr", line);
                if let Some(app) = app_handle.read().await.as_ref() {
                    let _ = app.emit("log:line", &entry);
                }
            }
        });
    }
}

pub(crate) async fn wait_for_health(
    http: &Client,
    internal_port: u16,
    internal_secret: &str,
) -> Option<HealthResponse> {
    let health_url = format!("http://127.0.0.1:{internal_port}/internal/health");
    let deadline = tokio::time::Instant::now() + Duration::from_secs(HEALTH_TIMEOUT_SECS);
    while tokio::time::Instant::now() < deadline {
        if let Ok(resp) = http
            .get(&health_url)
            .header("X-Internal-Secret", internal_secret)
            .timeout(Duration::from_millis(800))
            .send()
            .await
        {
            if resp.status().is_success() {
                if let Ok(body) = resp.json::<HealthResponse>().await {
                    return Some(body);
                }
            }
        }
        tokio::time::sleep(Duration::from_millis(HEALTH_POLL_INTERVAL_MS)).await;
    }
    None
}

#[cfg(unix)]
pub(crate) fn kill_process_group(pid: Option<u32>, force: bool) {
    if let Some(p) = pid {
        let sig = if force { libc::SIGKILL } else { libc::SIGTERM };
        unsafe {
            let _ = libc::killpg(p as libc::pid_t, sig);
        }
    }
}

#[cfg(not(unix))]
pub(crate) fn kill_process_group(_pid: Option<u32>, _force: bool) {}
