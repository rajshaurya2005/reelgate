use super::{err_str, AccountWrapper, AccountsWrapper, AppState};
use crate::db;
use crate::models::{
    AccountAddInput, AccountMeta, AccountUpdateInput, ChallengeSubmitResult, OkResult,
    TestLoginResult,
};
use crate::vault::generate_id;
use reqwest::Method;
use tauri::State;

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

#[allow(clippy::too_many_arguments)]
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
            let _ = state.vault.delete_account(&account_id);
            Err(err_str(err))
        }
    }
}

#[allow(clippy::too_many_arguments)]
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
pub async fn account_delete(
    state: State<'_, AppState>,
    account_id: String,
) -> Result<OkResult, String> {
    if !state.sidecar.is_running().await {
        return Err("Start the MCP server before removing an account.".to_string());
    }
    let _: serde_json::Value = state
        .sidecar
        .request_json(
            Method::DELETE,
            &format!("/internal/accounts/{account_id}"),
            None,
        )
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
