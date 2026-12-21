use super::{err_str, AppState, JobWrapper};
use crate::db;
use crate::models::{InternalJob, JobsPage};
use reqwest::Method;
use tauri::State;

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
        return state
            .sidecar
            .request_json(Method::GET, &path, None)
            .await
            .map_err(err_str);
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
    scheduled_for: Option<String>,
) -> Result<InternalJob, String> {
    let mut payload = serde_json::Map::new();
    if let Some(c) = edited_caption {
        payload.insert("caption".to_string(), serde_json::Value::String(c));
    }
    if let Some(ts) = scheduled_for {
        payload.insert("scheduled_for".to_string(), serde_json::Value::String(ts));
    }
    let body = serde_json::Value::Object(payload);
    let res: JobWrapper = state
        .sidecar
        .request_json(
            Method::POST,
            &format!("/internal/jobs/{job_id}/approve"),
            Some(body),
        )
        .await
        .map_err(err_str)?;
    Ok(res.job)
}

#[tauri::command(rename_all = "snake_case")]
pub async fn update_job_cover(
    state: State<'_, AppState>,
    job_id: String,
    timestamp_sec: f64,
) -> Result<InternalJob, String> {
    if !timestamp_sec.is_finite() || timestamp_sec < 0.0 {
        return Err("timestamp_sec must be a finite non-negative number.".to_string());
    }
    let body = serde_json::json!({ "timestamp_sec": timestamp_sec });
    let res: JobWrapper = state
        .sidecar
        .request_json(
            Method::POST,
            &format!("/internal/jobs/{job_id}/cover"),
            Some(body),
        )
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
        .request_json(
            Method::POST,
            &format!("/internal/jobs/{job_id}/reject"),
            Some(body),
        )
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
