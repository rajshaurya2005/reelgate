use super::store::VaultData;
use super::VaultError;
use aes_gcm::{
    aead::{Aead, KeyInit},
    Aes256Gcm, Nonce,
};
use chrono::Utc;
use rand::RngCore;
use sha2::{Digest, Sha256};
use std::fs::{self, File};
use std::io::Write;
use std::path::Path;

const VAULT_MAGIC: &[u8; 4] = b"IAV1";
const NONCE_LEN: usize = 12;

pub(crate) fn now_iso() -> String {
    Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Secs, true)
}

pub(crate) fn sha256_hex(input: &str) -> String {
    hex::encode(Sha256::digest(input.as_bytes()))
}

pub(crate) fn encrypt_bytes(dek: &[u8; 32], plaintext: &[u8]) -> Result<Vec<u8>, VaultError> {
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

pub(crate) fn decrypt_bytes(dek: &[u8; 32], blob: &[u8]) -> Result<Vec<u8>, VaultError> {
    if blob.len() < NONCE_LEN + 16 {
        return Err(VaultError::Corrupt);
    }
    let cipher = Aes256Gcm::new_from_slice(dek).map_err(|_| VaultError::Crypto)?;
    let nonce = Nonce::from_slice(&blob[..NONCE_LEN]);
    cipher
        .decrypt(nonce, &blob[NONCE_LEN..])
        .map_err(|_| VaultError::Crypto)
}

pub(crate) fn read_vault_file(path: &Path, dek: &[u8; 32]) -> Result<VaultData, VaultError> {
    let raw = fs::read(path)?;
    if raw.len() < VAULT_MAGIC.len() + NONCE_LEN + 16 || &raw[..4] != VAULT_MAGIC {
        return Err(VaultError::Corrupt);
    }
    let plaintext = decrypt_bytes(dek, &raw[4..])?;
    let data: VaultData = serde_json::from_slice(&plaintext)?;
    Ok(data)
}

pub(crate) fn write_vault_file_atomic(
    path: &Path,
    dek: &[u8; 32],
    data: &VaultData,
) -> Result<(), VaultError> {
    let parent = path.parent().unwrap_or_else(|| Path::new("."));
    fs::create_dir_all(parent)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(parent, fs::Permissions::from_mode(0o700));
    }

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
    let tmp_path = parent.join(format!(
        ".vault.bin.tmp.{}.{}",
        std::process::id(),
        hex::encode(suffix)
    ));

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
