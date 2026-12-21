use super::crypto::{
    decrypt_bytes, encrypt_bytes, now_iso, read_vault_file, sha256_hex, write_vault_file_atomic,
};
use super::{generate_secret_token, SecretProvider, VaultError};
use base64::{engine::general_purpose::STANDARD as B64_STD, Engine as _};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AccountSecret {
    pub username: String,
    pub password: String,
    pub totp_seed: Option<String>,
    pub ig_session_json: Option<String>,
    pub version: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(crate) struct VaultData {
    pub(crate) schema_version: u32,
    pub(crate) version: u64,
    pub(crate) mcp_token_hash: String,
    pub(crate) mcp_token_ciphertext: String,
    pub(crate) mcp_token_rotated_at: String,
    pub(crate) accounts: BTreeMap<String, AccountSecret>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LeaseResponse {
    pub username: String,
    pub password: String,
    pub totp_seed: Option<String>,
    pub ig_session_json: Option<String>,
    pub version: u64,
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
