use crate::models::{
    ErrorEnvelope, HealthResponse, LogLine, McpConnectionInfo, McpSnippets, ServerState,
    ServerStatus,
};
use crate::redact::{redact_text, LogBuffer};
use crate::vault::{generate_secret_token, start_callback_server, Vault, VaultCallbackHandle};
use futures_util::StreamExt;
use reqwest::{Client, Method, StatusCode};
use serde::de::DeserializeOwned;
use serde::Serialize;
use std::net::{SocketAddr, TcpListener};
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::Arc;
use std::time::Duration;
use tauri::{AppHandle, Emitter};
use thiserror::Error;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::process::{Child, ChildStdin, Command};
use tokio::sync::{watch, Mutex, RwLock};

const MAX_AUTO_RESTARTS: u32 = 3;
const HEALTH_POLL_INTERVAL_MS: u64 = 200;
const HEALTH_TIMEOUT_SECS: u64 = 10;
const HEARTBEAT_INTERVAL_SECS: u64 = 10;
const SHUTDOWN_GRACE_SECS: u64 = 3;

#[derive(Debug, Error)]
pub enum SidecarError {
    #[error("sidecar is not running")]
    NotRunning,
    #[error("port {0} is already in use")]
    PortInUse(u16),
    #[error("invalid port {0}")]
    InvalidPort(u16),
    #[error("io error: {0}")]
    Io(#[from] std::io::Error),
    #[error("vault error: {0}")]
    Vault(#[from] crate::vault::VaultError),
    #[error("http error: {0}")]
    Http(#[from] reqwest::Error),
    #[error("sidecar startup timed out waiting for health check")]
    StartupTimeout,
    #[error("sidecar error ({code}): {message}")]
    Remote {
        status: u16,
        code: String,
        message: String,
    },
    #[error("{0}")]
    Other(String),
}

#[derive(Debug, Clone, Serialize)]
pub struct BootstrapPayload {
    pub internal_secret: String,
    pub internal_port: u16,
    pub mcp_port: u16,
    pub vault_callback_url: String,
    pub data_dir: String,
    pub ffmpeg_path: String,
    pub ffprobe_path: String,
    pub ytdlp_path: String,
}

/// Checks whether a TCP port on `127.0.0.1` is free to bind.
pub fn is_port_available(port: u16) -> bool {
    if port == 0 {
        return false;
    }
    TcpListener::bind(SocketAddr::from(([127, 0, 0, 1], port))).is_ok()
}

/// Picks an ephemeral free TCP port on `127.0.0.1`.
pub fn pick_free_port() -> Result<u16, SidecarError> {
    let listener = TcpListener::bind(SocketAddr::from(([127, 0, 0, 1], 0)))?;
    Ok(listener.local_addr()?.port())
}

/// Builds client configuration snippets matching `docs/CONTRACT.md` Section 8.
pub fn build_connection_info(port: u16, token: String, token_rotated_at: String) -> McpConnectionInfo {
    let url = format!("http://127.0.0.1:{port}/mcp");
    let claude_code = format!(
        "claude mcp add --transport http insta-agent {url} \\\n  --header \"Authorization: Bearer {token}\""
    );
    let cursor = serde_json::to_string_pretty(&serde_json::json!({
        "mcpServers": {
            "insta-agent": {
                "url": url,
                "headers": {
                    "Authorization": format!("Bearer {token}")
                }
            }
        }
    }))
    .unwrap_or_default();
    let agy = serde_json::to_string_pretty(&serde_json::json!({
        "mcpServers": {
            "insta-agent": {
                "serverUrl": url,
                "headers": {
                    "Authorization": format!("Bearer {token}")
                }
            }
        }
    }))
    .unwrap_or_default();

    McpConnectionInfo {
        url,
        port,
        token,
        token_rotated_at,
        snippets: McpSnippets {
            claude_code,
            cursor,
            agy,
        },
    }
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

fn resolve_sidecar_command(resource_dir: Option<&Path>) -> (Command, String) {
    if let Some(res) = resource_dir {
        let bundled = res.join("sidecar").join("insta-agent-sidecar");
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
    let desc = format!("{} run --project sidecar python -m sidecar.main", uv_bin.display());
    (cmd, desc)
}

struct RunningProcess {
    child: Child,
    pid: Option<u32>,
    stdin: Option<ChildStdin>,
    internal_port: u16,
    internal_secret: String,
    vault_callback: VaultCallbackHandle,
    stop_tx: watch::Sender<bool>,
}

pub struct SidecarManager {
    data_dir: PathBuf,
    resource_dir: Option<PathBuf>,
    vault: Arc<Vault>,
    log_buffer: Arc<LogBuffer>,
    http: Client,
    status: Arc<RwLock<ServerStatus>>,
    running: Arc<Mutex<Option<RunningProcess>>>,
    app_handle: Arc<RwLock<Option<AppHandle>>>,
    intentional_stop: Arc<RwLock<bool>>,
}

impl SidecarManager {
    pub fn new(
        data_dir: PathBuf,
        resource_dir: Option<PathBuf>,
        vault: Arc<Vault>,
        log_buffer: Arc<LogBuffer>,
        initial_port: u16,
    ) -> Self {
        let http = Client::builder()
            .timeout(Duration::from_secs(30))
            .build()
            .expect("reqwest client");
        Self {
            data_dir,
            resource_dir,
            vault,
            log_buffer,
            http,
            status: Arc::new(RwLock::new(ServerStatus::stopped(initial_port))),
            running: Arc::new(Mutex::new(None)),
            app_handle: Arc::new(RwLock::new(None)),
            intentional_stop: Arc::new(RwLock::new(false)),
        }
    }

    pub async fn set_app_handle(&self, handle: AppHandle) {
        *self.app_handle.write().await = Some(handle);
    }

    pub fn ytdlp_path(&self) -> PathBuf {
        find_binary("yt-dlp", &self.data_dir, self.resource_dir.as_deref())
    }

    pub fn ffmpeg_path(&self) -> PathBuf {
        find_binary("ffmpeg", &self.data_dir, self.resource_dir.as_deref())
    }

    pub fn ffprobe_path(&self) -> PathBuf {
        find_binary("ffprobe", &self.data_dir, self.resource_dir.as_deref())
    }

    pub async fn current_status(&self) -> ServerStatus {
        self.status.read().await.clone()
    }

    pub async fn is_running(&self) -> bool {
        matches!(self.status.read().await.state, ServerState::Running)
    }

    async fn set_status(&self, new_status: ServerStatus) {
        *self.status.write().await = new_status.clone();
        if let Some(app) = self.app_handle.read().await.as_ref() {
            let _ = app.emit("sidecar:status", &new_status);
        }
    }

    async fn emit_log(&self, level: &str, logger: &str, message: impl AsRef<str>) {
        let line = self.log_buffer.push_host(level, logger, message);
        if let Some(app) = self.app_handle.read().await.as_ref() {
            let _ = app.emit("log:line", &line);
        }
    }

    pub async fn set_port(&self, port: u16) -> Result<ServerStatus, SidecarError> {
        if port == 0 {
            return Err(SidecarError::InvalidPort(port));
        }
        let mut st = self.status.read().await.clone();
        st.mcp_port = port;
        self.set_status(st.clone()).await;
        Ok(st)
    }

    pub async fn start(self: &Arc<Self>, port_override: Option<u16>) -> Result<ServerStatus, SidecarError> {
        let current = self.status.read().await.clone();
        if current.state == ServerState::Running {
            return Ok(current);
        }

        let target_port = port_override.unwrap_or(current.mcp_port);
        if !is_port_available(target_port) {
            let err_status = ServerStatus {
                state: ServerState::Error,
                mcp_port: target_port,
                last_error: Some(format!("Port {target_port} is already in use")),
                ..ServerStatus::stopped(target_port)
            };
            self.set_status(err_status).await;
            return Err(SidecarError::PortInUse(target_port));
        }

        *self.intentional_stop.write().await = false;
        self.spawn_once(target_port).await
    }

    async fn spawn_once(self: &Arc<Self>, mcp_port: u16) -> Result<ServerStatus, SidecarError> {
        let mut starting = ServerStatus::stopped(mcp_port);
        starting.state = ServerState::Starting;
        self.set_status(starting).await;

        let internal_port = pick_free_port()?;
        let internal_secret = generate_secret_token();
        let vault_callback = start_callback_server(self.vault.clone(), internal_secret.clone()).await?;

        let bootstrap = BootstrapPayload {
            internal_secret: internal_secret.clone(),
            internal_port,
            mcp_port,
            vault_callback_url: vault_callback.url.clone(),
            data_dir: self.data_dir.display().to_string(),
            ffmpeg_path: self.ffmpeg_path().display().to_string(),
            ffprobe_path: self.ffprobe_path().display().to_string(),
            ytdlp_path: self.ytdlp_path().display().to_string(),
        };

        let (mut cmd, cmd_desc) = resolve_sidecar_command(self.resource_dir.as_deref());
        cmd.stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        #[cfg(unix)]
        {
            cmd.process_group(0);
        }

        self.emit_log("INFO", "host.sidecar", format!("Starting sidecar ({cmd_desc}) on MCP port {mcp_port}"))
            .await;

        let mut child = match cmd.spawn() {
            Ok(c) => c,
            Err(err) => {
                let mut vc = vault_callback;
                vc.stop();
                let msg = format!("Failed to spawn sidecar: {err}");
                self.emit_log("ERROR", "host.sidecar", &msg).await;
                let mut s = ServerStatus::stopped(mcp_port);
                s.state = ServerState::Error;
                s.last_error = Some(msg);
                self.set_status(s).await;
                return Err(SidecarError::Io(err));
            }
        };

        let pid = child.id();
        let mut stdin = child
            .stdin
            .take()
            .ok_or_else(|| SidecarError::Other("failed to open sidecar stdin".into()))?;
        let stdout = child.stdout.take();
        let stderr = child.stderr.take();

        // Write single-line bootstrap JSON followed by newline and keep stdin open for EOF watchdog
        let json_line = serde_json::to_string(&bootstrap)
            .map_err(|e| SidecarError::Other(e.to_string()))?;
        if let Err(err) = stdin.write_all(format!("{json_line}\n").as_bytes()).await {
            let mut vc = vault_callback;
            vc.stop();
            let _ = child.kill().await;
            return Err(SidecarError::Io(err));
        }
        stdin.flush().await?;

        // Pipe stdout/stderr to redacted LogBuffer + Tauri events
        let app_clone = self.app_handle.clone();
        let buf_clone = self.log_buffer.clone();
        if let Some(out) = stdout {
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
        let app_clone = self.app_handle.clone();
        let buf_clone = self.log_buffer.clone();
        if let Some(err_stream) = stderr {
            tokio::spawn(async move {
                let mut lines = BufReader::new(err_stream).lines();
                while let Ok(Some(line)) = lines.next_line().await {
                    let entry = buf_clone.push_host("WARNING", "sidecar.stderr", line);
                    if let Some(app) = app_clone.read().await.as_ref() {
                        let _ = app.emit("log:line", &entry);
                    }
                }
            });
        }

        let (stop_tx, stop_rx) = watch::channel(false);
        {
            let mut guard = self.running.lock().await;
            *guard = Some(RunningProcess {
                child,
                pid,
                stdin: Some(stdin),
                internal_port,
                internal_secret: internal_secret.clone(),
                vault_callback,
                stop_tx,
            });
        }

        // Poll GET /internal/health every 200ms up to 10s
        let health_url = format!("http://127.0.0.1:{internal_port}/internal/health");
        let deadline = tokio::time::Instant::now() + Duration::from_secs(HEALTH_TIMEOUT_SECS);
        let mut healthy: Option<HealthResponse> = None;

        while tokio::time::Instant::now() < deadline {
            if let Ok(resp) = self
                .http
                .get(&health_url)
                .header("X-Internal-Secret", &internal_secret)
                .timeout(Duration::from_millis(800))
                .send()
                .await
            {
                if resp.status().is_success() {
                    if let Ok(body) = resp.json::<HealthResponse>().await {
                        healthy = Some(body);
                        break;
                    }
                }
            }
            tokio::time::sleep(Duration::from_millis(HEALTH_POLL_INTERVAL_MS)).await;
        }

        let Some(health) = healthy else {
            self.force_cleanup_process().await;
            let msg = "Sidecar failed health check within 10s".to_string();
            self.emit_log("ERROR", "host.sidecar", &msg).await;
            let mut s = ServerStatus::stopped(mcp_port);
            s.state = ServerState::Error;
            s.last_error = Some(msg);
            self.set_status(s).await;
            return Err(SidecarError::StartupTimeout);
        };

        let running_status = ServerStatus {
            state: ServerState::Running,
            mcp_port: health.mcp_port,
            uptime_sec: Some(health.uptime_sec),
            version: Some(health.version),
            ytdlp_version: health.ytdlp_version,
            ffmpeg_version: health.ffmpeg_version,
            active_jobs: health.active_jobs,
            last_error: None,
        };
        self.set_status(running_status.clone()).await;
        self.emit_log("INFO", "host.sidecar", "Sidecar is healthy and ready").await;

        // Spawn SSE bridge task
        self.spawn_sse_bridge(internal_port, internal_secret.clone(), stop_rx.clone());
        // Spawn 10s heartbeat & auto-restart watchdog
        self.spawn_heartbeat(internal_port, internal_secret, mcp_port, stop_rx);

        Ok(running_status)
    }

    fn spawn_sse_bridge(
        self: &Arc<Self>,
        internal_port: u16,
        internal_secret: String,
        mut stop_rx: watch::Receiver<bool>,
    ) {
        let http = self.http.clone();
        let app_handle = self.app_handle.clone();
        let log_buffer = self.log_buffer.clone();
        let url = format!("http://127.0.0.1:{internal_port}/internal/events");

        tokio::spawn(async move {
            let mut backoff_ms = 500u64;
            loop {
                if *stop_rx.borrow() {
                    break;
                }

                let resp = tokio::select! {
                    _ = stop_rx.changed() => break,
                    r = http.get(&url).header("X-Internal-Secret", &internal_secret).timeout(Duration::from_secs(3600)).send() => r,
                };

                let Ok(resp) = resp else {
                    tokio::select! {
                        _ = stop_rx.changed() => break,
                        _ = tokio::time::sleep(Duration::from_millis(backoff_ms)) => {}
                    }
                    backoff_ms = (backoff_ms * 2).min(5000);
                    continue;
                };

                if !resp.status().is_success() {
                    tokio::select! {
                        _ = stop_rx.changed() => break,
                        _ = tokio::time::sleep(Duration::from_millis(backoff_ms)) => {}
                    }
                    backoff_ms = (backoff_ms * 2).min(5000);
                    continue;
                }

                backoff_ms = 500;
                let mut stream = resp.bytes_stream();
                let mut buffer = String::new();
                let mut current_event: Option<String> = None;
                let mut current_data: Vec<String> = Vec::new();

                loop {
                    let chunk = tokio::select! {
                        _ = stop_rx.changed() => return,
                        c = stream.next() => c,
                    };
                    let Some(Ok(bytes)) = chunk else {
                        break;
                    };
                    buffer.push_str(&String::from_utf8_lossy(&bytes));
                    while let Some(pos) = buffer.find('\n') {
                        let line = buffer[..pos].trim_end_matches('\r').to_string();
                        buffer.drain(..=pos);

                        if line.is_empty() {
                            if let Some(ev_name) = current_event.take() {
                                let raw_data = current_data.join("\n");
                                current_data.clear();
                                if let Ok(mut payload) = serde_json::from_str::<serde_json::Value>(&raw_data) {
                                    if ev_name == "log:line" {
                                        if let Ok(entry) = serde_json::from_value::<LogLine>(payload.clone()) {
                                            let redacted = log_buffer.push(entry);
                                            payload = serde_json::to_value(&redacted).unwrap_or(payload);
                                        }
                                    }
                                    if let Some(app) = app_handle.read().await.as_ref() {
                                        let _ = app.emit(&ev_name, &payload);
                                    }
                                }
                            } else {
                                current_data.clear();
                            }
                        } else if line.starts_with(':') {
                            continue;
                        } else if let Some(ev) = line.strip_prefix("event:") {
                            current_event = Some(ev.trim().to_string());
                        } else if let Some(data) = line.strip_prefix("data:") {
                            current_data.push(data.trim_start().to_string());
                        }
                    }
                }
            }
        });
    }

    fn spawn_heartbeat(
        self: &Arc<Self>,
        internal_port: u16,
        internal_secret: String,
        mcp_port: u16,
        mut stop_rx: watch::Receiver<bool>,
    ) {
        let mgr = Arc::clone(self);
        let health_url = format!("http://127.0.0.1:{internal_port}/internal/health");

        tokio::spawn(async move {
            loop {
                tokio::select! {
                    _ = stop_rx.changed() => break,
                    _ = tokio::time::sleep(Duration::from_secs(HEARTBEAT_INTERVAL_SECS)) => {}
                }
                if *stop_rx.borrow() || *mgr.intentional_stop.read().await {
                    break;
                }

                match mgr
                    .http
                    .get(&health_url)
                    .header("X-Internal-Secret", &internal_secret)
                    .timeout(Duration::from_secs(3))
                    .send()
                    .await
                {
                    Ok(resp) if resp.status().is_success() => {
                        if let Ok(h) = resp.json::<HealthResponse>().await {
                            mgr.set_status(ServerStatus {
                                state: ServerState::Running,
                                mcp_port: h.mcp_port,
                                uptime_sec: Some(h.uptime_sec),
                                version: Some(h.version),
                                ytdlp_version: h.ytdlp_version,
                                ffmpeg_version: h.ffmpeg_version,
                                active_jobs: h.active_jobs,
                                last_error: None,
                            })
                            .await;
                        }
                    }
                    _ => {
                        if *mgr.intentional_stop.read().await {
                            break;
                        }
                        mgr.emit_log("WARNING", "host.sidecar", "Heartbeat failed; attempting auto-restart")
                            .await;
                        mgr.attempt_restart_loop(mcp_port).await;
                        break;
                    }
                }
            }
        });
    }

    async fn attempt_restart_loop(self: &Arc<Self>, mcp_port: u16) {
        for attempt in 1..=MAX_AUTO_RESTARTS {
            if *self.intentional_stop.read().await {
                return;
            }
            let delay_secs = 1u64 << (attempt - 1); // 1s, 2s, 4s
            self.emit_log(
                "WARNING",
                "host.sidecar",
                format!("Restart attempt {attempt}/{MAX_AUTO_RESTARTS} in {delay_secs}s"),
            )
            .await;
            tokio::time::sleep(Duration::from_secs(delay_secs)).await;
            self.force_cleanup_process().await;
            if *self.intentional_stop.read().await {
                return;
            }
            if self.spawn_once(mcp_port).await.is_ok() {
                return;
            }
        }
        let mut s = ServerStatus::stopped(mcp_port);
        s.state = ServerState::Error;
        s.last_error = Some(format!("Sidecar crashed after {MAX_AUTO_RESTARTS} restart attempts"));
        self.set_status(s).await;
    }

    async fn force_cleanup_process(&self) {
        let mut guard = self.running.lock().await;
        if let Some(mut proc_handle) = guard.take() {
            let _ = proc_handle.stop_tx.send(true);
            proc_handle.stdin.take();
            kill_process_group(proc_handle.pid, false);
            let _ = tokio::time::timeout(
                Duration::from_secs(SHUTDOWN_GRACE_SECS),
                proc_handle.child.wait(),
            )
            .await;
            kill_process_group(proc_handle.pid, true);
            let _ = proc_handle.child.wait().await;
            proc_handle.vault_callback.stop();
        }
    }

    pub async fn stop(self: &Arc<Self>) -> Result<ServerStatus, SidecarError> {
        *self.intentional_stop.write().await = true;
        let port = self.status.read().await.mcp_port;
        let mut stopping = ServerStatus::stopped(port);
        stopping.state = ServerState::Stopping;
        self.set_status(stopping).await;

        let proc_opt = self.running.lock().await.take();
        if let Some(mut proc_handle) = proc_opt {
            let _ = proc_handle.stop_tx.send(true);

            // 1. POST /internal/shutdown
            let shutdown_url = format!("http://127.0.0.1:{}/internal/shutdown", proc_handle.internal_port);
            let _ = self
                .http
                .post(&shutdown_url)
                .header("X-Internal-Secret", &proc_handle.internal_secret)
                .timeout(Duration::from_secs(3))
                .send()
                .await;

            // 2. Close stdin (triggers EOF watchdog)
            proc_handle.stdin.take();

            // 3. SIGTERM process group
            kill_process_group(proc_handle.pid, false);

            // 4. 3s grace period -> SIGKILL
            let exited = tokio::time::timeout(
                Duration::from_secs(SHUTDOWN_GRACE_SECS),
                proc_handle.child.wait(),
            )
            .await;
            if exited.is_err() {
                kill_process_group(proc_handle.pid, true);
                let _ = proc_handle.child.wait().await;
            }
            proc_handle.vault_callback.stop();
        }

        let stopped = ServerStatus::stopped(port);
        self.set_status(stopped.clone()).await;
        self.emit_log("INFO", "host.sidecar", "Sidecar stopped").await;
        Ok(stopped)
    }

    pub async fn restart(self: &Arc<Self>) -> Result<ServerStatus, SidecarError> {
        let port = self.status.read().await.mcp_port;
        self.stop().await?;
        self.start(Some(port)).await
    }

    async fn internal_endpoint(&self, path: &str) -> Result<(String, String), SidecarError> {
        let guard = self.running.lock().await;
        let proc_handle = guard.as_ref().ok_or(SidecarError::NotRunning)?;
        Ok((
            format!("http://127.0.0.1:{}{}", proc_handle.internal_port, path),
            proc_handle.internal_secret.clone(),
        ))
    }

    pub async fn request_json<T: DeserializeOwned>(
        &self,
        method: Method,
        path: &str,
        body: Option<serde_json::Value>,
    ) -> Result<T, SidecarError> {
        let (url, secret) = self.internal_endpoint(path).await?;
        let mut req = self.http.request(method, &url).header("X-Internal-Secret", secret);
        if let Some(b) = body {
            req = req.json(&b);
        }
        let resp = req.send().await?;
        let status = resp.status();
        let text = resp.text().await?;
        if !status.is_success() {
            let (code, message) = parse_error_envelope(status, &text);
            return Err(SidecarError::Remote {
                status: status.as_u16(),
                code,
                message: redact_text(&message),
            });
        }
        serde_json::from_str::<T>(&text).map_err(|e| SidecarError::Other(format!("invalid JSON from sidecar: {e}")))
    }
}

fn parse_error_envelope(status: StatusCode, body: &str) -> (String, String) {
    if let Ok(env) = serde_json::from_str::<ErrorEnvelope>(body) {
        return (env.error.code, env.error.message);
    }
    (format!("HTTP_{}", status.as_u16()), body.chars().take(240).collect())
}

#[cfg(unix)]
fn kill_process_group(pid: Option<u32>, force: bool) {
    if let Some(p) = pid {
        let sig = if force { libc::SIGKILL } else { libc::SIGTERM };
        unsafe {
            let _ = libc::killpg(p as libc::pid_t, sig);
        }
    }
}

#[cfg(not(unix))]
fn kill_process_group(_pid: Option<u32>, _force: bool) {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn snippets_use_loopback_ipv4_and_contract_format() {
        let info = build_connection_info(38471, "tok_abc123".into(), "2026-01-01T00:00:00Z".into());
        assert_eq!(info.url, "http://127.0.0.1:38471/mcp");
        assert!(!info.url.contains("localhost"));
        assert!(info.snippets.claude_code.contains("claude mcp add --transport http insta-agent http://127.0.0.1:38471/mcp"));
        assert!(info.snippets.claude_code.contains("Authorization: Bearer tok_abc123"));

        let cursor_json: serde_json::Value = serde_json::from_str(&info.snippets.cursor).unwrap();
        assert_eq!(
            cursor_json["mcpServers"]["insta-agent"]["url"],
            "http://127.0.0.1:38471/mcp"
        );
        assert_eq!(
            cursor_json["mcpServers"]["insta-agent"]["headers"]["Authorization"],
            "Bearer tok_abc123"
        );

        let agy_json: serde_json::Value = serde_json::from_str(&info.snippets.agy).unwrap();
        assert_eq!(
            agy_json["mcpServers"]["insta-agent"]["serverUrl"],
            "http://127.0.0.1:38471/mcp"
        );
    }

    #[test]
    fn port_helpers_detect_busy_and_pick_free() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let busy_port = listener.local_addr().unwrap().port();
        assert!(!is_port_available(busy_port));
        assert!(!is_port_available(0));
        drop(listener);

        let free = pick_free_port().unwrap();
        assert!(free > 0);
        assert!(is_port_available(free));
    }
}
