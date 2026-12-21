mod crypto;
mod server;
mod store;
#[cfg(test)]
mod tests;

pub use server::{build_callback_router, start_callback_server, VaultCallbackHandle};
pub use store::{AccountSecret, LeaseResponse, Vault};

use base64::{
    engine::general_purpose::{STANDARD as B64_STD, URL_SAFE_NO_PAD},
    Engine as _,
};
use rand::RngCore;
use thiserror::Error;

pub const KEYCHAIN_SERVICE: &str = "com.reelgate.vault";
pub const KEYCHAIN_ACCOUNT: &str = "master-dek";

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

#[derive(Clone)]
pub struct InMemorySecretProvider {
    pub(crate) dek: [u8; 32],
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

pub fn generate_secret_token() -> String {
    let mut buf = [0u8; 32];
    rand::thread_rng().fill_bytes(&mut buf);
    URL_SAFE_NO_PAD.encode(buf)
}

pub fn generate_id(prefix: &str) -> String {
    format!("{prefix}_{}", ulid::Ulid::new())
}
