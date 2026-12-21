use aes_gcm::{
    aead::{Aead, KeyInit},
    Aes256Gcm, Nonce,
};
use axum::{
    extract::{Path as AxumPath, State},
    http::{HeaderMap, StatusCode},
    response::{IntoResponse, Response},
    routing::{get, post, put},
    Json, Router,
};
use base64::{engine::general_purpose::{STANDARD as B64_STD, URL_SAFE_NO_PAD}, Engine as _};
use chrono::Utc;
use rand::RngCore;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::fs::{self, File};
use std::io::Write;
use std::net::SocketAddr;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use subtle::ConstantTimeEq;
use thiserror::Error;
use tokio::net::TcpListener;
use tokio::sync::oneshot;

pub const KEYCHAIN_SERVICE: &str = "com.insta-agent.vault";
pub const KEYCHAIN_ACCOUNT: &str = "master-dek";
const VAULT_MAGIC: &[u8; 4] = b"IAV1";
const NONCE_LEN: usize = 12;

#[derive(Debug, Error)]
pub enum VaultError {
    #[error("keychain error: {0}")]
    Keychain(String),
    #[error("io error: {0}")]
    Io(#[from] std::io::Error),
    #[error("serialization error: {0}")]
    Serde(#[from] serde_json::Error),
    #[error("encryption error")]
    Crypto,
    #[error("corrupted vault file")]
    Corrupt,
    #[error("stale vault write rejected (disk version {disk}, attempted {attempted})")]
    StaleVersion { disk: u64, attempted: u64 },
    #[error("account not found: {0}")]
    AccountNotFound(String),
    #[error("session version conflict (current {current}, expected {expected})")]
    VersionConflict { current: u64, expected: u64 },
    #[error("vault mutex poisoned")]
    Poisoned,
}

pub trait SecretProvider: Send + Sync {
    fn get_or_create_dek(&self) -> Result<[u8; 32], VaultError>;
}

/// Real OS Keychain DEK provider (`service="com.insta-agent.vault"`, `account="master-dek"`).
pub struct KeychainSecretProvider;

impl SecretProvider for KeychainSecretProvider {
    fn get_or_create_dek(&self) -> Result<[u8; 32], VaultError> {
        let entry = keyring::Entry::new(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT)
            .map_err(|e| VaultError::Keychain(e.to_string()))?;

        match entry.get_password() {
            Ok(encoded) => {
                let raw = B64_STD
                    .decode(encoded.trim())
                    .map_err(|e| VaultError::Keychain(format!("invalid stored DEK: {e}")))?;
                let dek: [u8; 32] = raw
                    .try_into()
                    .map_err(|_| VaultError::Keychain("stored DEK must be 32 bytes".to_string()))?;
                Ok(dek)
            }
            Err(keyring::Error::NoEntry) => {
                let mut dek = [0u8; 32];
                rand::thread_rng().fill_bytes(&mut dek);
                let encoded = B64_STD.encode(dek);
                entry
                    .set_password(&encoded)
                    .map_err(|e| VaultError::Keychain(e.to_string()))?;
                Ok(dek)
            }
            Err(err) => Err(VaultError::Keychain(err.to_string())),
        }
    }
}

/// Deterministic/in-memory DEK provider for unit tests (never touches real OS Keychain).
#[derive(Clone)]
pub struct InMemorySecretProvider {
    dek: [u8; 32],
}

impl InMemorySecretProvider {
    pub fn random() -> Self {
        let mut dek = [0u8; 32];
        rand::thread_rng().fill_bytes(&mut dek);
        Self { dek }
    }
}

impl SecretProvider for InMemorySecretProvider {
    fn get_or_create_dek(&self) -> Result<[u8; 32], VaultError> {
        Ok(self.dek)
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AccountSecret {
    pub username: String,
    pub password: String,
    pub totp_seed: Option<String>,
    pub ig_session_json: Option<String>,
    pub version: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct VaultData {
    schema_version: u32,
    version: u64,
    mcp_token_hash: String,
    mcp_token_ciphertext: String,
    mcp_token_rotated_at: String,
    accounts: BTreeMap<String, AccountSecret>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LeaseResponse {
    pub username: String,
    pub password: String,
    pub totp_seed: Option<String>,
    pub ig_session_json: Option<String>,
    pub version: u64,
}

pub fn generate_secret_token() -> String {
    let mut buf = [0u8; 32];
    rand::thread_rng().fill_bytes(&mut buf);
    URL_SAFE_NO_PAD.encode(buf)
}

pub fn generate_id(prefix: &str) -> String {
    format!("{prefix}_{}", ulid::Ulid::new())
}

fn now_iso() -> String {
    Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Secs, true)
}

fn sha256_hex(input: &str) -> String {
    hex::encode(Sha256::digest(input.as_bytes()))
}

fn encrypt_bytes(dek: &[u8; 32], plaintext: &[u8]) -> Result<Vec<u8>, VaultError> {
    let cipher = Aes256Gcm::new_from_slice(dek).map_err(|_| VaultError::Crypto)?;
    let mut nonce_bytes = [0u8; NONCE_LEN];
    rand::thread_rng().fill_bytes(&mut nonce_bytes);
    let nonce = Nonce::from_slice(&nonce_bytes);
    let ciphertext = cipher
        .encrypt(nonce, plaintext)
        .map_err(|_| VaultError::Crypto)?;

    let mut out = Vec::with_capacity(NONCE_LEN + ciphertext.len());
    out.extend_from_slice(&nonce_bytes);
    out.extend_from_slice(&ciphertext);
    Ok(out)
}

fn decrypt_bytes(dek: &[u8; 32], blob: &[u8]) -> Result<Vec<u8>, VaultError> {
    if blob.len() < NONCE_LEN + 16 {
        return Err(VaultError::Corrupt);
    }
    let cipher = Aes256Gcm::new_from_slice(dek).map_err(|_| VaultError::Crypto)?;
    let nonce = Nonce::from_slice(&blob[..NONCE_LEN]);
    cipher
        .decrypt(nonce, &blob[NONCE_LEN..])
        .map_err(|_| VaultError::Crypto)
}

fn read_vault_file(path: &Path, dek: &[u8; 32]) -> Result<VaultData, VaultError> {
    let raw = fs::read(path)?;
    if raw.len() < VAULT_MAGIC.len() + NONCE_LEN + 16 || &raw[..4] != VAULT_MAGIC {
        return Err(VaultError::Corrupt);
    }
    let plaintext = decrypt_bytes(dek, &raw[4..])?;
    let data: VaultData = serde_json::from_slice(&plaintext)?;
    Ok(data)
}

fn write_vault_file_atomic(path: &Path, dek: &[u8; 32], data: &VaultData) -> Result<(), VaultError> {
    let parent = path.parent().unwrap_or_else(|| Path::new("."));
    fs::create_dir_all(parent)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(parent, fs::Permissions::from_mode(0o700));
    }

    // Reject stale writes if a newer version is already on disk
    if path.exists() {
        let on_disk = read_vault_file(path, dek)?;
        if data.version <= on_disk.version {
            return Err(VaultError::StaleVersion {
                disk: on_disk.version,
                attempted: data.version,
            });
        }
    }

    let plaintext = serde_json::to_vec(data)?;
    let encrypted = encrypt_bytes(dek, &plaintext)?;
    let mut payload = Vec::with_capacity(VAULT_MAGIC.len() + encrypted.len());
    payload.extend_from_slice(VAULT_MAGIC);
    payload.extend_from_slice(&encrypted);

    let mut suffix = [0u8; 6];
    rand::thread_rng().fill_bytes(&mut suffix);
    let tmp_path = parent.join(format!(".vault.bin.tmp.{}.{}", std::process::id(), hex::encode(suffix)));

    let res = (|| -> Result<(), std::io::Error> {
        let mut file = File::create(&tmp_path)?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            file.set_permissions(fs::Permissions::from_mode(0o600))?;
        }
        file.write_all(&payload)?;
        file.sync_all()?;
        drop(file);
        fs::rename(&tmp_path, path)?;
        if let Ok(dir) = File::open(parent) {
            let _ = dir.sync_all();
        }
        Ok(())
    })();

    if let Err(err) = res {
        let _ = fs::remove_file(&tmp_path);
        return Err(VaultError::Io(err));
    }

    Ok(())
}

pub struct Vault {
    path: PathBuf,
    dek: [u8; 32],
    inner: Mutex<VaultData>,
}

impl Vault {
    pub fn open(data_dir: &Path, provider: &dyn SecretProvider) -> Result<Self, VaultError> {
        fs::create_dir_all(data_dir)?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let _ = fs::set_permissions(data_dir, fs::Permissions::from_mode(0o700));
        }

        let path = data_dir.join("vault.bin");
        let dek = provider.get_or_create_dek()?;
        let data = if path.exists() {
            read_vault_file(&path, &dek)?
        } else {
            let token = generate_secret_token();
            let token_ct = B64_STD.encode(encrypt_bytes(&dek, token.as_bytes())?);
            let initial = VaultData {
                schema_version: 1,
                version: 1,
                mcp_token_hash: sha256_hex(&token),
                mcp_token_ciphertext: token_ct,
                mcp_token_rotated_at: now_iso(),
                accounts: BTreeMap::new(),
            };
            write_vault_file_atomic(&path, &dek, &initial)?;
            initial
        };

        Ok(Self {
            path,
            dek,
            inner: Mutex::new(data),
        })
    }

    fn decrypt_mcp_token(&self, data: &VaultData) -> Result<String, VaultError> {
        let blob = B64_STD
            .decode(&data.mcp_token_ciphertext)
            .map_err(|_| VaultError::Corrupt)?;
        let raw = decrypt_bytes(&self.dek, &blob)?;
        String::from_utf8(raw).map_err(|_| VaultError::Corrupt)
    }

    pub fn get_mcp_token(&self) -> Result<(String, String), VaultError> {
        let guard = self.inner.lock().map_err(|_| VaultError::Poisoned)?;
        let token = self.decrypt_mcp_token(&guard)?;
        Ok((token, guard.mcp_token_rotated_at.clone()))
    }

    pub fn rotate_mcp_token(&self) -> Result<(String, String), VaultError> {
        let mut guard = self.inner.lock().map_err(|_| VaultError::Poisoned)?;
        let mut next = guard.clone();
        let new_token = generate_secret_token();
        let rotated_at = now_iso();
        next.mcp_token_hash = sha256_hex(&new_token);
        next.mcp_token_ciphertext = B64_STD.encode(encrypt_bytes(&self.dek, new_token.as_bytes())?);
        next.mcp_token_rotated_at = rotated_at.clone();
        next.version += 1;

        write_vault_file_atomic(&self.path, &self.dek, &next)?;
        *guard = next;
        Ok((new_token, rotated_at))
    }

    pub fn put_account(
        &self,
        account_id: &str,
        username: String,
        password: String,
        totp_seed: Option<String>,
    ) -> Result<u64, VaultError> {
        let mut guard = self.inner.lock().map_err(|_| VaultError::Poisoned)?;
        let mut next = guard.clone();
        let acc_ver = next
            .accounts
            .get(account_id)
            .map(|a| a.version + 1)
            .unwrap_or(1);
        let existing_session = next
            .accounts
            .get(account_id)
            .and_then(|a| a.ig_session_json.clone());

        next.accounts.insert(
            account_id.to_string(),
            AccountSecret {
                username,
                password,
                totp_seed,
                ig_session_json: existing_session,
                version: acc_ver,
            },
        );
        next.version += 1;
        write_vault_file_atomic(&self.path, &self.dek, &next)?;
        *guard = next;
        Ok(acc_ver)
    }

    pub fn delete_account(&self, account_id: &str) -> Result<bool, VaultError> {
        let mut guard = self.inner.lock().map_err(|_| VaultError::Poisoned)?;
        if !guard.accounts.contains_key(account_id) {
            return Ok(false);
        }
        let mut next = guard.clone();
        next.accounts.remove(account_id);
        next.version += 1;
        write_vault_file_atomic(&self.path, &self.dek, &next)?;
        *guard = next;
        Ok(true)
    }

    pub fn lease_account(&self, account_id: &str) -> Result<LeaseResponse, VaultError> {
        let guard = self.inner.lock().map_err(|_| VaultError::Poisoned)?;
        let secret = guard
            .accounts
            .get(account_id)
            .ok_or_else(|| VaultError::AccountNotFound(account_id.to_string()))?;
        Ok(LeaseResponse {
            username: secret.username.clone(),
            password: secret.password.clone(),
            totp_seed: secret.totp_seed.clone(),
            ig_session_json: secret.ig_session_json.clone(),
            version: secret.version,
        })
    }

    pub fn update_session(
        &self,
        account_id: &str,
        ig_session_json: String,
        expected_version: u64,
    ) -> Result<u64, VaultError> {
        let mut guard = self.inner.lock().map_err(|_| VaultError::Poisoned)?;
        let current = guard
            .accounts
            .get(account_id)
            .ok_or_else(|| VaultError::AccountNotFound(account_id.to_string()))?;
        if current.version != expected_version {
            return Err(VaultError::VersionConflict {
                current: current.version,
                expected: expected_version,
            });
        }

        let mut next = guard.clone();
        let entry = next
            .accounts
            .get_mut(account_id)
            .ok_or_else(|| VaultError::AccountNotFound(account_id.to_string()))?;
        entry.ig_session_json = Some(ig_session_json);
        entry.version += 1;
        let new_ver = entry.version;
        next.version += 1;

        write_vault_file_atomic(&self.path, &self.dek, &next)?;
        *guard = next;
        Ok(new_ver)
    }

    pub fn vault_path(&self) -> &Path {
        &self.path
    }
}

#[derive(Clone)]
struct CallbackState {
    vault: Arc<Vault>,
    internal_secret: Arc<String>,
}

fn verify_internal_secret(headers: &HeaderMap, expected: &str) -> bool {
    let Some(raw) = headers.get("x-internal-secret").and_then(|v| v.to_str().ok()) else {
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
        return error_response(StatusCode::UNAUTHORIZED, "UNAUTHORIZED", "Invalid X-Internal-Secret");
    }
    match state.vault.lease_account(&req.account_id) {
        Ok(lease) => (StatusCode::OK, Json(lease)).into_response(),
        Err(VaultError::AccountNotFound(id)) => {
            error_response(StatusCode::NOT_FOUND, "ACCOUNT_NOT_FOUND", &format!("Account {id} not found"))
        }
        Err(err) => error_response(StatusCode::INTERNAL_SERVER_ERROR, "VAULT_ERROR", &err.to_string()),
    }
}

async fn handle_session_update(
    State(state): State<CallbackState>,
    headers: HeaderMap,
    AxumPath(account_id): AxumPath<String>,
    Json(req): Json<SessionUpdateRequest>,
) -> Response {
    if !verify_internal_secret(&headers, &state.internal_secret) {
        return error_response(StatusCode::UNAUTHORIZED, "UNAUTHORIZED", "Invalid X-Internal-Secret");
    }
    match state
        .vault
        .update_session(&account_id, req.ig_session_json, req.expected_version)
    {
        Ok(version) => (StatusCode::OK, Json(serde_json::json!({ "version": version }))).into_response(),
        Err(VaultError::AccountNotFound(id)) => {
            error_response(StatusCode::NOT_FOUND, "ACCOUNT_NOT_FOUND", &format!("Account {id} not found"))
        }
        Err(VaultError::VersionConflict { current, expected }) => error_response(
            StatusCode::CONFLICT,
            "VERSION_CONFLICT",
            &format!("Expected version {expected}, current version is {current}"),
        ),
        Err(err) => error_response(StatusCode::INTERNAL_SERVER_ERROR, "VAULT_ERROR", &err.to_string()),
    }
}

async fn handle_mcp_token(State(state): State<CallbackState>, headers: HeaderMap) -> Response {
    if !verify_internal_secret(&headers, &state.internal_secret) {
        return error_response(StatusCode::UNAUTHORIZED, "UNAUTHORIZED", "Invalid X-Internal-Secret");
    }
    match state.vault.get_mcp_token() {
        Ok((token, _)) => (StatusCode::OK, Json(serde_json::json!({ "mcp_token": token }))).into_response(),
        Err(err) => error_response(StatusCode::INTERNAL_SERVER_ERROR, "VAULT_ERROR", &err.to_string()),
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

/// Starts the loopback Vault Callback HTTP server on `127.0.0.1:0`.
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

#[cfg(test)]
mod tests {
    use super::*;
    use reqwest::Client;
    use tempfile::tempdir;

    #[test]
    fn encrypts_persists_with_0600_and_enforces_monotonic_version() {
        let dir = tempdir().unwrap();
        let provider = InMemorySecretProvider::random();
        let vault = Vault::open(dir.path(), &provider).unwrap();

        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = fs::metadata(vault.vault_path()).unwrap().permissions().mode() & 0o777;
            assert_eq!(mode, 0o600);
        }

        let (tok1, _) = vault.get_mcp_token().unwrap();
        let (tok2, _) = vault.rotate_mcp_token().unwrap();
        assert_ne!(tok1, tok2);

        let v1 = vault
            .put_account("acc_test", "user".into(), "secretpw".into(), Some("SEED".into()))
            .unwrap();
        assert_eq!(v1, 1);

        // Raw file must not contain plaintext secrets
        let raw = fs::read(vault.vault_path()).unwrap();
        let raw_str = String::from_utf8_lossy(&raw);
        assert!(!raw_str.contains("secretpw"));
        assert!(!raw_str.contains("SEED"));
        assert!(!raw_str.contains(&tok2));

        // Reopen with same DEK
        let vault2 = Vault::open(dir.path(), &provider).unwrap();
        let (reloaded_tok, _) = vault2.get_mcp_token().unwrap();
        assert_eq!(reloaded_tok, tok2);
        let lease = vault2.lease_account("acc_test").unwrap();
        assert_eq!(lease.password, "secretpw");
        assert_eq!(lease.version, 1);

        // Optimistic concurrency on session updates
        let v2 = vault2
            .update_session("acc_test", r#"{"sessionid":"abc"}"#.into(), 1)
            .unwrap();
        assert_eq!(v2, 2);
        let conflict = vault2.update_session("acc_test", "{}".into(), 1).unwrap_err();
        assert!(matches!(conflict, VaultError::VersionConflict { current: 2, expected: 1 }));

        // Stale outer vault write rejected
        let stale = VaultData {
            schema_version: 1,
            version: 1,
            mcp_token_hash: "x".into(),
            mcp_token_ciphertext: "x".into(),
            mcp_token_rotated_at: now_iso(),
            accounts: BTreeMap::new(),
        };
        let err = write_vault_file_atomic(vault.vault_path(), &provider.dek, &stale).unwrap_err();
        assert!(matches!(err, VaultError::StaleVersion { .. }));
    }

    #[tokio::test]
    async fn callback_server_enforces_secret_and_serves_routes() {
        let dir = tempdir().unwrap();
        let provider = InMemorySecretProvider::random();
        let vault = Arc::new(Vault::open(dir.path(), &provider).unwrap());
        vault
            .put_account("acc_1", "alice".into(), "pw1".into(), None)
            .unwrap();
        let (expected_token, _) = vault.get_mcp_token().unwrap();

        let secret = "boot-secret-123".to_string();
        let mut srv = start_callback_server(vault, secret.clone()).await.unwrap();
        let client = Client::new();

        // Missing secret -> 401
        let unauth = client
            .get(format!("{}/vault/mcp-token", srv.url))
            .send()
            .await
            .unwrap();
        assert_eq!(unauth.status(), StatusCode::UNAUTHORIZED);

        // Valid secret -> mcp token
        let tok_res: serde_json::Value = client
            .get(format!("{}/vault/mcp-token", srv.url))
            .header("X-Internal-Secret", &secret)
            .send()
            .await
            .unwrap()
            .json()
            .await
            .unwrap();
        assert_eq!(tok_res["mcp_token"], expected_token);

        // Lease existing account
        let lease_res: LeaseResponse = client
            .post(format!("{}/vault/lease", srv.url))
            .header("X-Internal-Secret", &secret)
            .json(&serde_json::json!({ "account_id": "acc_1" }))
            .send()
            .await
            .unwrap()
            .json()
            .await
            .unwrap();
        assert_eq!(lease_res.username, "alice");
        assert_eq!(lease_res.version, 1);

        // Lease missing -> 404
        let missing = client
            .post(format!("{}/vault/lease", srv.url))
            .header("X-Internal-Secret", &secret)
            .json(&serde_json::json!({ "account_id": "acc_missing" }))
            .send()
            .await
            .unwrap();
        assert_eq!(missing.status(), StatusCode::NOT_FOUND);

        // Update session with wrong version -> 409
        let conflict = client
            .put(format!("{}/vault/session/acc_1", srv.url))
            .header("X-Internal-Secret", &secret)
            .json(&serde_json::json!({ "ig_session_json": "{}", "expected_version": 99 }))
            .send()
            .await
            .unwrap();
        assert_eq!(conflict.status(), StatusCode::CONFLICT);

        // Update session with right version -> 200
        let updated: serde_json::Value = client
            .put(format!("{}/vault/session/acc_1", srv.url))
            .header("X-Internal-Secret", &secret)
            .json(&serde_json::json!({ "ig_session_json": "{\"ok\":true}", "expected_version": 1 }))
            .send()
            .await
            .unwrap()
            .json()
            .await
            .unwrap();
        assert_eq!(updated["version"], 2);

        srv.stop();
    }
}
