use super::{Vault, VaultError};
use axum::{
    extract::{Path as AxumPath, State},
    http::{HeaderMap, StatusCode},
    response::{IntoResponse, Response},
    routing::{get, post, put},
    Json, Router,
};
use serde::Deserialize;
use std::net::SocketAddr;
use std::sync::Arc;
use subtle::ConstantTimeEq;
use tokio::net::TcpListener;
use tokio::sync::oneshot;

#[derive(Clone)]
struct CallbackState {
    vault: Arc<Vault>,
    internal_secret: Arc<String>,
}

fn verify_internal_secret(headers: &HeaderMap, expected: &str) -> bool {
    let Some(raw) = headers
        .get("x-internal-secret")
        .and_then(|v| v.to_str().ok())
    else {
        return false;
    };
    raw.as_bytes().ct_eq(expected.as_bytes()).unwrap_u8() == 1
}

fn error_response(status: StatusCode, code: &str, message: &str) -> Response {
    (
        status,
        Json(serde_json::json!({
            "error": {
                "code": code,
                "message": message,
                "details": {}
            }
        })),
    )
        .into_response()
}

#[derive(Debug, Deserialize)]
struct LeaseRequest {
    account_id: String,
}

#[derive(Debug, Deserialize)]
struct SessionUpdateRequest {
    ig_session_json: String,
    expected_version: u64,
}

async fn handle_lease(
    State(state): State<CallbackState>,
    headers: HeaderMap,
    Json(req): Json<LeaseRequest>,
) -> Response {
    if !verify_internal_secret(&headers, &state.internal_secret) {
        return error_response(
            StatusCode::UNAUTHORIZED,
            "UNAUTHORIZED",
            "Invalid X-Internal-Secret",
        );
    }
    match state.vault.lease_account(&req.account_id) {
        Ok(lease) => (StatusCode::OK, Json(lease)).into_response(),
        Err(VaultError::AccountNotFound(id)) => error_response(
            StatusCode::NOT_FOUND,
            "ACCOUNT_NOT_FOUND",
            &format!("Account {id} not found"),
        ),
        Err(err) => error_response(
            StatusCode::INTERNAL_SERVER_ERROR,
            "VAULT_ERROR",
            &err.to_string(),
        ),
    }
}

async fn handle_session_update(
    State(state): State<CallbackState>,
    headers: HeaderMap,
    AxumPath(account_id): AxumPath<String>,
    Json(req): Json<SessionUpdateRequest>,
) -> Response {
    if !verify_internal_secret(&headers, &state.internal_secret) {
        return error_response(
            StatusCode::UNAUTHORIZED,
            "UNAUTHORIZED",
            "Invalid X-Internal-Secret",
        );
    }
    match state
        .vault
        .update_session(&account_id, req.ig_session_json, req.expected_version)
    {
        Ok(version) => (
            StatusCode::OK,
            Json(serde_json::json!({ "version": version })),
        )
            .into_response(),
        Err(VaultError::AccountNotFound(id)) => error_response(
            StatusCode::NOT_FOUND,
            "ACCOUNT_NOT_FOUND",
            &format!("Account {id} not found"),
        ),
        Err(VaultError::VersionConflict { current, expected }) => error_response(
            StatusCode::CONFLICT,
            "VERSION_CONFLICT",
            &format!("Expected version {expected}, current version is {current}"),
        ),
        Err(err) => error_response(
            StatusCode::INTERNAL_SERVER_ERROR,
            "VAULT_ERROR",
            &err.to_string(),
        ),
    }
}

async fn handle_mcp_token(State(state): State<CallbackState>, headers: HeaderMap) -> Response {
    if !verify_internal_secret(&headers, &state.internal_secret) {
        return error_response(
            StatusCode::UNAUTHORIZED,
            "UNAUTHORIZED",
            "Invalid X-Internal-Secret",
        );
    }
    match state.vault.get_mcp_token() {
        Ok((token, _)) => (
            StatusCode::OK,
            Json(serde_json::json!({ "mcp_token": token })),
        )
            .into_response(),
        Err(err) => error_response(
            StatusCode::INTERNAL_SERVER_ERROR,
            "VAULT_ERROR",
            &err.to_string(),
        ),
    }
}

pub fn build_callback_router(vault: Arc<Vault>, internal_secret: String) -> Router {
    let state = CallbackState {
        vault,
        internal_secret: Arc::new(internal_secret),
    };
    Router::new()
        .route("/vault/lease", post(handle_lease))
        .route("/vault/session/{account_id}", put(handle_session_update))
        .route("/vault/mcp-token", get(handle_mcp_token))
        .with_state(state)
}

pub struct VaultCallbackHandle {
    pub url: String,
    pub port: u16,
    shutdown_tx: Option<oneshot::Sender<()>>,
}

impl VaultCallbackHandle {
    pub fn stop(&mut self) {
        if let Some(tx) = self.shutdown_tx.take() {
            let _ = tx.send(());
        }
    }
}

pub async fn start_callback_server(
    vault: Arc<Vault>,
    internal_secret: String,
) -> Result<VaultCallbackHandle, VaultError> {
    let listener = TcpListener::bind(SocketAddr::from(([127, 0, 0, 1], 0))).await?;
    let port = listener.local_addr()?.port();
    let router = build_callback_router(vault, internal_secret);
    let (tx, rx) = oneshot::channel::<()>();

    tokio::spawn(async move {
        let _ = axum::serve(listener, router)
            .with_graceful_shutdown(async {
                let _ = rx.await;
            })
            .await;
    });

    Ok(VaultCallbackHandle {
        url: format!("http://127.0.0.1:{port}"),
        port,
        shutdown_tx: Some(tx),
    })
}
