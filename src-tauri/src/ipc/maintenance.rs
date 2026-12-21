use super::{err_str, AppState};
use crate::db;
use crate::models::{DiagnosticsExport, LogLine, YtDlpUpdateCheck, YtDlpUpdateResult};
use crate::redact::redact_text;
use crate::updater;
use chrono::Utc;
use reqwest::Method;
use std::fs;
use tauri::State;

#[tauri::command(rename_all = "snake_case")]
pub async fn check_ytdlp_update(state: State<'_, AppState>) -> Result<YtDlpUpdateCheck, String> {
    let path = state.sidecar.ytdlp_path();
    updater::check_ytdlp_update(&path).await.map_err(err_str)
}

#[tauri::command(rename_all = "snake_case")]
pub async fn update_ytdlp(state: State<'_, AppState>) -> Result<YtDlpUpdateResult, String> {
    let (target_path, result) = updater::update_ytdlp(&state.data_dir)
        .await
        .map_err(err_str)?;
    if state.sidecar.is_running().await {
        let _: serde_json::Value = state
            .sidecar
            .request_json(
                Method::POST,
                "/internal/binaries",
                Some(serde_json::json!({ "ytdlp_path": target_path.display().to_string() })),
            )
            .await
            .map_err(err_str)?;
    }
    state.log_buffer.push_host(
        "INFO",
        "host.updater",
        format!("Updated yt-dlp to {} (sha256 verified)", result.version),
    );
    Ok(result)
}

#[tauri::command(rename_all = "snake_case")]
pub async fn get_recent_logs(state: State<'_, AppState>) -> Result<Vec<LogLine>, String> {
    Ok(state.log_buffer.snapshot())
}

#[tauri::command(rename_all = "snake_case")]
pub async fn export_diagnostics(state: State<'_, AppState>) -> Result<DiagnosticsExport, String> {
    let status = state.sidecar.current_status().await;
    let logs = state.log_buffer.snapshot();
    let accounts_count = db::list_accounts(&state.db_path())
        .map(|a| a.len())
        .unwrap_or(0);
    let jobs_count = db::list_jobs(&state.db_path(), None, None, 1, 0)
        .map(|p| p.total)
        .unwrap_or(0);

    let report = serde_json::json!({
        "generated_at": Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Secs, true),
        "app_version": env!("CARGO_PKG_VERSION"),
        "platform": std::env::consts::OS,
        "arch": std::env::consts::ARCH,
        "server_status": status,
        "accounts_count": accounts_count,
        "jobs_count": jobs_count,
        "logs": logs,
    });

    let sanitized = redact_text(&serde_json::to_string_pretty(&report).map_err(err_str)?);
    let stamp = Utc::now().format("%Y%m%dT%H%M%SZ");
    let out_path = state.data_dir.join(format!("diagnostics-{stamp}.json"));
    fs::write(&out_path, sanitized).map_err(err_str)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&out_path, fs::Permissions::from_mode(0o600));
    }

    Ok(DiagnosticsExport {
        path: out_path.display().to_string(),
    })
}
