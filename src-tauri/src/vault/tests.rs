use super::crypto::{now_iso, write_vault_file_atomic};
use super::store::VaultData;
use super::*;
use axum::http::StatusCode;
use reqwest::Client;
use std::collections::BTreeMap;
use std::fs;
use std::sync::Arc;
use tempfile::tempdir;

#[test]
fn encrypts_persists_with_0600_and_enforces_monotonic_version() {
    let dir = tempdir().unwrap();
    let provider = InMemorySecretProvider::random();
    let vault = Vault::open(dir.path(), &provider).unwrap();

    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = fs::metadata(vault.vault_path())
            .unwrap()
            .permissions()
            .mode()
            & 0o777;
        assert_eq!(mode, 0o600);
    }

    let (tok1, _) = vault.get_mcp_token().unwrap();
    let (tok2, _) = vault.rotate_mcp_token().unwrap();
    assert_ne!(tok1, tok2);

    let v1 = vault
        .put_account(
            "acc_test",
            "user".into(),
            "secretpw".into(),
            Some("SEED".into()),
        )
        .unwrap();
    assert_eq!(v1, 1);

    let raw = fs::read(vault.vault_path()).unwrap();
    let raw_str = String::from_utf8_lossy(&raw);
    assert!(!raw_str.contains("secretpw"));
    assert!(!raw_str.contains("SEED"));
    assert!(!raw_str.contains(&tok2));

    let vault2 = Vault::open(dir.path(), &provider).unwrap();
    let (reloaded_tok, _) = vault2.get_mcp_token().unwrap();
    assert_eq!(reloaded_tok, tok2);
    let lease = vault2.lease_account("acc_test").unwrap();
    assert_eq!(lease.password, "secretpw");
    assert_eq!(lease.version, 1);

    let v2 = vault2
        .update_session("acc_test", r#"{"sessionid":"abc"}"#.into(), 1)
        .unwrap();
    assert_eq!(v2, 2);
    let conflict = vault2
        .update_session("acc_test", "{}".into(), 1)
        .unwrap_err();
    assert!(matches!(
        conflict,
        VaultError::VersionConflict {
            current: 2,
            expected: 1
        }
    ));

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

    let unauth = client
        .get(format!("{}/vault/mcp-token", srv.url))
        .send()
        .await
        .unwrap();
    assert_eq!(unauth.status(), StatusCode::UNAUTHORIZED);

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

    let missing = client
        .post(format!("{}/vault/lease", srv.url))
        .header("X-Internal-Secret", &secret)
        .json(&serde_json::json!({ "account_id": "acc_missing" }))
        .send()
        .await
        .unwrap();
    assert_eq!(missing.status(), StatusCode::NOT_FOUND);

    let conflict = client
        .put(format!("{}/vault/session/acc_1", srv.url))
        .header("X-Internal-Secret", &secret)
        .json(&serde_json::json!({ "ig_session_json": "{}", "expected_version": 99 }))
        .send()
        .await
        .unwrap();
    assert_eq!(conflict.status(), StatusCode::CONFLICT);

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
