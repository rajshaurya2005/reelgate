use super::{err_str, AppState};
use crate::models::{McpConnectionInfo, ServerStatus};
use crate::sidecar::{build_connection_info, pick_free_port as find_free_port};
use reqwest::Method;
use tauri::State;

#[tauri::command(rename_all = "snake_case")]
pub async fn server_start(
    state: State<'_, AppState>,
    port: Option<u16>,
) -> Result<ServerStatus, String> {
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
pub async fn set_server_port(
    state: State<'_, AppState>,
    port: u16,
) -> Result<ServerStatus, String> {
    let st = state.sidecar.set_port(port).await.map_err(err_str)?;
    state.save_port_setting(port)?;
    Ok(st)
}

#[tauri::command(rename_all = "snake_case")]
pub async fn pick_free_port() -> Result<u16, String> {
    find_free_port().map_err(err_str)
}

#[tauri::command(rename_all = "snake_case")]
pub async fn get_mcp_connection_info(
    state: State<'_, AppState>,
) -> Result<McpConnectionInfo, String> {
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
