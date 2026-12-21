use crate::db;
use crate::models::{
    AccountAddInput, AccountMeta, AccountUpdateInput, AppSettings, ChallengeSubmitResult,
    DiagnosticsExport, InternalJob, JobsPage, LogLine, McpConnectionInfo, OkResult, ServerStatus,
    TestLoginResult, YtDlpUpdateCheck, YtDlpUpdateResult,
};
use crate::redact::{redact_text, LogBuffer};
use crate::sidecar::{build_connection_info, pick_free_port as find_free_port, SidecarManager};
use crate::updater;
use crate::vault::{generate_id, Vault};
use chrono::Utc;
use reqwest::Method;
use serde::Deserialize;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use tauri::State;

pub struct AppState {
    pub data_dir: PathBuf,
    pub vault: Arc<Vault>,
    pub sidecar: Arc<SidecarManager>,
    pub log_buffer: Arc<LogBuffer>,
}

impl AppState {
    pub fn db_path(&self) -> PathBuf {
        self.data_dir.join("jobs.db")
    }

    pub fn settings_path(&self) -> PathBuf {
        self.data_dir.join("settings.json")
    }

    pub fn save_port_setting(&self, port: u16) -> Result<(), String> {
        let settings = AppSettings { mcp_port: port };
        let raw = serde_json::to_string_pretty(&settings).map_err(|e| e.to_string())?;
        fs::write(self.settings_path(), raw).map_err(|e| e.to_string())?;
        Ok(())
    }
}

pub fn load_settings(data_dir: &Path) -> AppSettings {
    let path = data_dir.join("settings.json");
    fs::read_to_string(path)
        .ok()
        .and_then(|s| serde_json::from_str::<AppSettings>(&s).ok())
        .filter(|s| s.mcp_port > 0)
        .unwrap_or_default()
}

fn err_str(e: impl std::fmt::Display) -> String {
    redact_text(&e.to_string())
}

#[derive(Debug, Deserialize)]
struct AccountsWrapper {
    accounts: Vec<AccountMeta>,
}

#[derive(Debug, Deserialize)]
struct AccountWrapper {
    account: AccountMeta,
}

#[derive(Debug, Deserialize)]
struct JobWrapper {
    job: InternalJob,
}

#[tauri::command(rename_all = "snake_case")]
pub async fn server_start(state: State<'_, AppState>, port: Option<u16>) -> Result<ServerStatus, String> {
    if let Some(p) = port {
        state.save_port_setting(p)?;
    }
    state.sidecar.start(port).await.map_err(err_str)
}

#[tauri::command(rename_all = "snake_case")]
pub async fn server_stop(state: State<'_, AppState>) -> Result<ServerStatus, String> {
    state.sidecar.stop().await.map_err(err_str)
}

#[tauri::command(rename_all = "snake_case")]
pub async fn server_restart(state: State<'_, AppState>) -> Result<ServerStatus, String> {
    state.sidecar.restart().await.map_err(err_str)
}

#[tauri::command(rename_all = "snake_case")]
pub async fn server_status(state: State<'_, AppState>) -> Result<ServerStatus, String> {
    Ok(state.sidecar.current_status().await)
}

#[tauri::command(rename_all = "snake_case")]
pub async fn set_server_port(state: State<'_, AppState>, port: u16) -> Result<ServerStatus, String> {
    let st = state.sidecar.set_port(port).await.map_err(err_str)?;
    state.save_port_setting(port)?;
    Ok(st)
}

#[tauri::command(rename_all = "snake_case")]
pub async fn pick_free_port() -> Result<u16, String> {
    find_free_port().map_err(err_str)
}

#[tauri::command(rename_all = "snake_case")]
pub async fn get_mcp_connection_info(state: State<'_, AppState>) -> Result<McpConnectionInfo, String> {
    let port = state.sidecar.current_status().await.mcp_port;
    let (token, rotated_at) = state.vault.get_mcp_token().map_err(err_str)?;
    Ok(build_connection_info(port, token, rotated_at))
}

#[tauri::command(rename_all = "snake_case")]
pub async fn rotate_mcp_token(state: State<'_, AppState>) -> Result<McpConnectionInfo, String> {
    let port = state.sidecar.current_status().await.mcp_port;
    let (token, rotated_at) = state.vault.rotate_mcp_token().map_err(err_str)?;

    if state.sidecar.is_running().await {
        let _: serde_json::Value = state
            .sidecar
            .request_json(
                Method::POST,
                "/internal/token",
                Some(serde_json::json!({ "mcp_token": token })),
            )
            .await
            .map_err(err_str)?;
    }

    state
        .log_buffer
        .push_host("INFO", "host.auth", "MCP Bearer token rotated");
    Ok(build_connection_info(port, token, rotated_at))
}

#[tauri::command(rename_all = "snake_case")]
pub async fn list_accounts(state: State<'_, AppState>) -> Result<Vec<AccountMeta>, String> {
    if state.sidecar.is_running().await {
        let res: AccountsWrapper = state
            .sidecar
            .request_json(Method::GET, "/internal/accounts", None)
            .await
            .map_err(err_str)?;
        return Ok(res.accounts);
    }
    db::list_accounts(&state.db_path()).map_err(err_str)
}

#[tauri::command(rename_all = "snake_case")]
pub async fn account_add(
    state: State<'_, AppState>,
    label: String,
    handle: String,
    username: String,
    password: String,
    totp_seed: Option<String>,
    posting_mode: Option<String>,
    cooldown_minutes: Option<i64>,
    daily_cap: Option<i64>,
    style_hint: Option<String>,
) -> Result<AccountMeta, String> {
    if !state.sidecar.is_running().await {
        return Err("Start the MCP server before adding an account.".to_string());
    }

    let input = AccountAddInput {
        label,
        handle,
        username,
        password,
        totp_seed: totp_seed.filter(|s| !s.trim().is_empty()),
        posting_mode: posting_mode.unwrap_or_else(|| "approval_required".to_string()),
        cooldown_minutes: cooldown_minutes.unwrap_or(15),
        daily_cap: daily_cap.unwrap_or(5),
        style_hint: style_hint.filter(|s| !s.trim().is_empty()),
    };

    let account_id = generate_id("acc");
    // Store secrets in vault.bin FIRST; zero secrets ever sent to sidecar API
    state
        .vault
        .put_account(&account_id, input.username, input.password, input.totp_seed)
        .map_err(err_str)?;

    let payload = serde_json::json!({
        "account_id": account_id,
        "label": input.label,
        "handle": input.handle,
        "posting_mode": input.posting_mode,
        "cooldown_minutes": input.cooldown_minutes,
        "daily_cap": input.daily_cap,
        "style_hint": input.style_hint,
    });

    match state
        .sidecar
        .request_json::<AccountWrapper>(Method::POST, "/internal/accounts", Some(payload))
        .await
    {
        Ok(res) => Ok(res.account),
        Err(err) => {
            // Roll back vault entry if sidecar rejected metadata write
            let _ = state.vault.delete_account(&account_id);
            Err(err_str(err))
        }
    }
}

#[tauri::command(rename_all = "snake_case")]
pub async fn account_update_settings(
    state: State<'_, AppState>,
    account_id: String,
    label: Option<String>,
    handle: Option<String>,
    posting_mode: Option<String>,
    cooldown_minutes: Option<i64>,
    daily_cap: Option<i64>,
    style_hint: Option<String>,
    status: Option<String>,
) -> Result<AccountMeta, String> {
    let input = AccountUpdateInput {
        account_id: account_id.clone(),
        label,
        handle,
        posting_mode,
        cooldown_minutes,
        daily_cap,
        style_hint,
        status,
    };

    let mut body = serde_json::Map::new();
    if let Some(v) = input.label {
        body.insert("label".into(), serde_json::json!(v));
    }
    if let Some(v) = input.handle {
        body.insert("handle".into(), serde_json::json!(v));
    }
    if let Some(v) = input.posting_mode {
        body.insert("posting_mode".into(), serde_json::json!(v));
    }
    if let Some(v) = input.cooldown_minutes {
        body.insert("cooldown_minutes".into(), serde_json::json!(v));
    }
    if let Some(v) = input.daily_cap {
        body.insert("daily_cap".into(), serde_json::json!(v));
    }
    if let Some(v) = input.style_hint {
        body.insert("style_hint".into(), serde_json::json!(v));
    }
    if let Some(v) = input.status {
        body.insert("status".into(), serde_json::json!(v));
    }

    let res: AccountWrapper = state
        .sidecar
        .request_json(
            Method::PATCH,
            &format!("/internal/accounts/{account_id}"),
            Some(serde_json::Value::Object(body)),
        )
        .await
        .map_err(err_str)?;
    Ok(res.account)
}

#[tauri::command(rename_all = "snake_case")]
pub async fn account_delete(state: State<'_, AppState>, account_id: String) -> Result<OkResult, String> {
    if !state.sidecar.is_running().await {
        return Err("Start the MCP server before removing an account.".to_string());
    }
    let _: serde_json::Value = state
        .sidecar
        .request_json(Method::DELETE, &format!("/internal/accounts/{account_id}"), None)
        .await
        .map_err(err_str)?;
    state.vault.delete_account(&account_id).map_err(err_str)?;
    Ok(OkResult { ok: true })
}

#[tauri::command(rename_all = "snake_case")]
pub async fn account_test_login(
    state: State<'_, AppState>,
    account_id: String,
) -> Result<TestLoginResult, String> {
    state
        .sidecar
        .request_json(
            Method::POST,
            &format!("/internal/accounts/{account_id}/test-login"),
            Some(serde_json::json!({})),
        )
        .await
        .map_err(err_str)
}

#[tauri::command(rename_all = "snake_case")]
pub async fn account_submit_challenge(
    state: State<'_, AppState>,
    account_id: String,
    code: Option<String>,
    action: Option<String>,
) -> Result<ChallengeSubmitResult, String> {
    let mut body = serde_json::Map::new();
    if let Some(c) = code {
        body.insert("code".into(), serde_json::json!(c));
    }
    if let Some(a) = action {
        body.insert("action".into(), serde_json::json!(a));
    }
    state
        .sidecar
        .request_json(
            Method::POST,
            &format!("/internal/accounts/{account_id}/challenge"),
            Some(serde_json::Value::Object(body)),
        )
        .await
        .map_err(err_str)
}

#[tauri::command(rename_all = "snake_case")]
pub async fn list_jobs(
    state: State<'_, AppState>,
    account_id: Option<String>,
    status: Option<String>,
    limit: Option<i64>,
    offset: Option<i64>,
) -> Result<JobsPage, String> {
    let lim = limit.unwrap_or(50).clamp(1, 200);
    let off = offset.unwrap_or(0).max(0);

    if state.sidecar.is_running().await {
        let mut params: Vec<String> = vec![format!("limit={lim}"), format!("offset={off}")];
        if let Some(ref a) = account_id {
            if !a.is_empty() {
                params.push(format!("account_id={a}"));
            }
        }
        if let Some(ref s) = status {
            if !s.is_empty() {
                params.push(format!("status={s}"));
            }
        }
        let path = format!("/internal/jobs?{}", params.join("&"));
        return state.sidecar.request_json(Method::GET, &path, None).await.map_err(err_str);
    }

    db::list_jobs(
        &state.db_path(),
        account_id.as_deref().filter(|s| !s.is_empty()),
        status.as_deref().filter(|s| !s.is_empty()),
        lim,
        off,
    )
    .map_err(err_str)
}

#[tauri::command(rename_all = "snake_case")]
pub async fn get_job(state: State<'_, AppState>, job_id: String) -> Result<InternalJob, String> {
    if state.sidecar.is_running().await {
        let res: JobWrapper = state
            .sidecar
            .request_json(Method::GET, &format!("/internal/jobs/{job_id}"), None)
            .await
            .map_err(err_str)?;
        return Ok(res.job);
    }
    db::get_job(&state.db_path(), &job_id)
        .map_err(err_str)?
        .ok_or_else(|| format!("Job {job_id} not found"))
}

#[tauri::command(rename_all = "snake_case")]
pub async fn approve_job(
    state: State<'_, AppState>,
    job_id: String,
    edited_caption: Option<String>,
) -> Result<InternalJob, String> {
    let body = match edited_caption {
        Some(c) => serde_json::json!({ "caption": c }),
        None => serde_json::json!({}),
    };
    let res: JobWrapper = state
        .sidecar
        .request_json(Method::POST, &format!("/internal/jobs/{job_id}/approve"), Some(body))
        .await
        .map_err(err_str)?;
    Ok(res.job)
}

#[tauri::command(rename_all = "snake_case")]
pub async fn reject_job(
    state: State<'_, AppState>,
    job_id: String,
    reason: Option<String>,
) -> Result<InternalJob, String> {
    let body = match reason {
        Some(r) => serde_json::json!({ "reason": r }),
        None => serde_json::json!({}),
    };
    let res: JobWrapper = state
        .sidecar
        .request_json(Method::POST, &format!("/internal/jobs/{job_id}/reject"), Some(body))
        .await
        .map_err(err_str)?;
    Ok(res.job)
}

#[tauri::command(rename_all = "snake_case")]
pub async fn cancel_job(state: State<'_, AppState>, job_id: String) -> Result<InternalJob, String> {
    let res: JobWrapper = state
        .sidecar
        .request_json(
            Method::POST,
            &format!("/internal/jobs/{job_id}/cancel"),
            Some(serde_json::json!({})),
        )
        .await
        .map_err(err_str)?;
    Ok(res.job)
}

#[tauri::command(rename_all = "snake_case")]
pub async fn check_ytdlp_update(state: State<'_, AppState>) -> Result<YtDlpUpdateCheck, String> {
    let path = state.sidecar.ytdlp_path();
    updater::check_ytdlp_update(&path).await.map_err(err_str)
}

#[tauri::command(rename_all = "snake_case")]
pub async fn update_ytdlp(state: State<'_, AppState>) -> Result<YtDlpUpdateResult, String> {
    let (target_path, result) = updater::update_ytdlp(&state.data_dir).await.map_err(err_str)?;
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
    let accounts_count = db::list_accounts(&state.db_path()).map(|a| a.len()).unwrap_or(0);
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
