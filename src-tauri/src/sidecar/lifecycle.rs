use super::{
    process::{
        is_port_available, kill_process_group, pick_free_port, resolve_sidecar_command,
        spawn_stdio_pipes, wait_for_health,
    },
    BootstrapPayload, RunningProcess, SidecarError, SidecarManager, MAX_AUTO_RESTARTS,
    SHUTDOWN_GRACE_SECS,
};
use crate::models::{ServerState, ServerStatus};
use crate::vault::{generate_secret_token, start_callback_server};
use std::process::Stdio;
use std::sync::Arc;
use std::time::Duration;
use tokio::io::AsyncWriteExt;
use tokio::sync::watch;

impl SidecarManager {
    pub async fn start(
        self: &Arc<Self>,
        port_override: Option<u16>,
    ) -> Result<ServerStatus, SidecarError> {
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

    pub(crate) async fn spawn_once(
        self: &Arc<Self>,
        mcp_port: u16,
    ) -> Result<ServerStatus, SidecarError> {
        let mut starting = ServerStatus::stopped(mcp_port);
        starting.state = ServerState::Starting;
        self.set_status(starting).await;

        let internal_port = pick_free_port()?;
        let internal_secret = generate_secret_token();
        let vault_callback =
            start_callback_server(self.vault.clone(), internal_secret.clone()).await?;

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
        cmd.process_group(0);

        self.emit_log(
            "INFO",
            "host.sidecar",
            format!("Starting sidecar ({cmd_desc}) on MCP port {mcp_port}"),
        )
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
        let (stdout, stderr) = (child.stdout.take(), child.stderr.take());

        let json_line =
            serde_json::to_string(&bootstrap).map_err(|e| SidecarError::Other(e.to_string()))?;
        if let Err(err) = stdin.write_all(format!("{json_line}\n").as_bytes()).await {
            let mut vc = vault_callback;
            vc.stop();
            let _ = child.kill().await;
            return Err(SidecarError::Io(err));
        }
        stdin.flush().await?;

        spawn_stdio_pipes(
            self.app_handle.clone(),
            self.log_buffer.clone(),
            stdout,
            stderr,
        );

        let (stop_tx, stop_rx) = watch::channel(false);
        *self.running.lock().await = Some(RunningProcess {
            child,
            pid,
            stdin: Some(stdin),
            internal_port,
            internal_secret: internal_secret.clone(),
            vault_callback,
            stop_tx,
        });

        let Some(health) = wait_for_health(&self.http, internal_port, &internal_secret).await
        else {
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
        self.emit_log("INFO", "host.sidecar", "Sidecar is healthy and ready")
            .await;

        self.spawn_sse_bridge(internal_port, internal_secret.clone(), stop_rx.clone());
        self.spawn_heartbeat(internal_port, internal_secret, mcp_port, stop_rx);

        Ok(running_status)
    }

    pub(crate) async fn attempt_restart_loop(self: &Arc<Self>, mcp_port: u16) {
        for attempt in 1..=MAX_AUTO_RESTARTS {
            if *self.intentional_stop.read().await {
                return;
            }
            let delay_secs = 1u64 << (attempt - 1);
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
        s.last_error = Some(format!(
            "Sidecar crashed after {MAX_AUTO_RESTARTS} restart attempts"
        ));
        self.set_status(s).await;
    }

    async fn force_cleanup_process(&self) {
        if let Some(mut proc_handle) = self.running.lock().await.take() {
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

        if let Some(mut proc_handle) = self.running.lock().await.take() {
            let _ = proc_handle.stop_tx.send(true);
            let shutdown_url = format!(
                "http://127.0.0.1:{}/internal/shutdown",
                proc_handle.internal_port
            );
            let _ = self
                .http
                .post(&shutdown_url)
                .header("X-Internal-Secret", &proc_handle.internal_secret)
                .timeout(Duration::from_secs(3))
                .send()
                .await;

            proc_handle.stdin.take();
            kill_process_group(proc_handle.pid, false);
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
        self.emit_log("INFO", "host.sidecar", "Sidecar stopped")
            .await;
        Ok(stopped)
    }

    pub async fn restart(self: &Arc<Self>) -> Result<ServerStatus, SidecarError> {
        let port = self.status.read().await.mcp_port;
        self.stop().await?;
        self.start(Some(port)).await
    }
}
