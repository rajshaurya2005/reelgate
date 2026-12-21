mod accounts;
mod jobs;
mod maintenance;
mod server;

pub use accounts::*;
pub use jobs::*;
pub use maintenance::*;
pub use server::*;

use crate::models::{AccountMeta, AppSettings, InternalJob};
use crate::redact::{redact_text, LogBuffer};
use crate::sidecar::SidecarManager;
use crate::vault::Vault;
use serde::Deserialize;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Arc;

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

pub(crate) fn err_str(e: impl std::fmt::Display) -> String {
    redact_text(&e.to_string())
}

#[derive(Debug, Deserialize)]
pub(crate) struct AccountsWrapper {
    pub(crate) accounts: Vec<AccountMeta>,
}

#[derive(Debug, Deserialize)]
pub(crate) struct AccountWrapper {
    pub(crate) account: AccountMeta,
}

#[derive(Debug, Deserialize)]
pub(crate) struct JobWrapper {
    pub(crate) job: InternalJob,
}
