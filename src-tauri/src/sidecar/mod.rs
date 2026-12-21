mod http;
mod lifecycle;
mod notify;
mod process;
mod snippets;
mod sse;
#[cfg(test)]
mod tests;

pub use process::{find_binary, is_port_available, pick_free_port};
pub use snippets::build_connection_info;

use crate::models::{ServerState, ServerStatus};
use crate::redact::LogBuffer;
use crate::vault::{Vault, VaultCallbackHandle};
use reqwest::Client;
use serde::Serialize;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;
use tauri::{AppHandle, Emitter};
use thiserror::Error;
use tokio::process::{Child, ChildStdin};
use tokio::sync::{watch, Mutex, RwLock};

pub(crate) const MAX_AUTO_RESTARTS: u32 = 3;
pub(crate) const HEALTH_POLL_INTERVAL_MS: u64 = 200;
pub(crate) const HEALTH_TIMEOUT_SECS: u64 = 10;
pub(crate) const HEARTBEAT_INTERVAL_SECS: u64 = 10;
pub(crate) const SHUTDOWN_GRACE_SECS: u64 = 3;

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

pub(crate) struct RunningProcess {
    pub(crate) child: Child,
    pub(crate) pid: Option<u32>,
    pub(crate) stdin: Option<ChildStdin>,
    pub(crate) internal_port: u16,
    pub(crate) internal_secret: String,
    pub(crate) vault_callback: VaultCallbackHandle,
    pub(crate) stop_tx: watch::Sender<bool>,
}

pub struct SidecarManager {
    pub(crate) data_dir: PathBuf,
    pub(crate) resource_dir: Option<PathBuf>,
    pub(crate) vault: Arc<Vault>,
    pub(crate) log_buffer: Arc<LogBuffer>,
    pub(crate) http: Client,
    pub(crate) status: Arc<RwLock<ServerStatus>>,
    pub(crate) running: Arc<Mutex<Option<RunningProcess>>>,
    pub(crate) app_handle: Arc<RwLock<Option<AppHandle>>>,
    pub(crate) intentional_stop: Arc<RwLock<bool>>,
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

    pub(crate) async fn set_status(&self, new_status: ServerStatus) {
        *self.status.write().await = new_status.clone();
        if let Some(app) = self.app_handle.read().await.as_ref() {
            let _ = app.emit("sidecar:status", &new_status);
        }
    }

    pub(crate) async fn emit_log(&self, level: &str, logger: &str, message: impl AsRef<str>) {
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
}
