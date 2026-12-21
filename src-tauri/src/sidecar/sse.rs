use super::{SidecarManager, HEARTBEAT_INTERVAL_SECS};
use crate::models::{HealthResponse, LogLine, ServerState, ServerStatus};
use futures_util::StreamExt;
use std::sync::Arc;
use std::time::Duration;
use tauri::Emitter;
use tokio::sync::watch;

impl SidecarManager {
    pub(crate) fn spawn_sse_bridge(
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
                                if let Ok(mut payload) =
                                    serde_json::from_str::<serde_json::Value>(&raw_data)
                                {
                                    if ev_name == "log:line" {
                                        if let Ok(entry) =
                                            serde_json::from_value::<LogLine>(payload.clone())
                                        {
                                            let redacted = log_buffer.push(entry);
                                            payload =
                                                serde_json::to_value(&redacted).unwrap_or(payload);
                                        }
                                    }
                                    if let Some(app) = app_handle.read().await.as_ref() {
                                        let _ = app.emit(&ev_name, &payload);
                                        super::notify::maybe_notify(app, &ev_name, &payload);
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

    pub(crate) fn spawn_heartbeat(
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
                        mgr.emit_log(
                            "WARNING",
                            "host.sidecar",
                            "Heartbeat failed; attempting auto-restart",
                        )
                        .await;
                        mgr.attempt_restart_loop(mcp_port).await;
                        break;
                    }
                }
            }
        });
    }
}
