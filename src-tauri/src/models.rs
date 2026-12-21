use serde::{Deserialize, Serialize};

pub const DEFAULT_MCP_PORT: u16 = 38471;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum AccountStatus {
    Ready,
    NeedsAuth,
    ChallengeRequired,
    RateLimited,
    Disabled,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum PostingMode {
    #[default]
    ApprovalRequired,
    AutoPost,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AccountMeta {
    pub account_id: String,
    pub label: String,
    pub handle: String,
    pub status: String,
    pub posting_mode: String,
    pub cooldown_minutes: i64,
    pub daily_cap: i64,
    pub daily_used: i64,
    pub daily_remaining: i64,
    pub cooldown_until: Option<String>,
    pub style_hint: Option<String>,
    pub last_login_at: Option<String>,
    pub last_error: Option<String>,
    pub created_at: String,
    pub updated_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct InternalJob {
    pub job_id: String,
    pub account_id: String,
    pub idempotency_key: String,
    pub video_id: String,
    pub canonical_url: String,
    pub title: Option<String>,
    pub caption: String,
    pub cover_timestamp_sec: Option<f64>,
    pub clip_start_sec: Option<f64>,
    pub clip_end_sec: Option<f64>,
    #[serde(default = "default_reframe_mode")]
    pub reframe_mode: String,
    pub scheduled_for: Option<String>,
    pub force_repost: bool,
    pub approval_required: bool,
    pub status: String,
    pub progress_pct: i64,
    pub warnings: Vec<String>,
    pub local_video_path: Option<String>,
    pub local_cover_path: Option<String>,
    pub ig_media_id: Option<String>,
    pub ig_permalink: Option<String>,
    pub error_code: Option<String>,
    pub error_message: Option<String>,
    pub created_at: String,
    pub updated_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct JobsPage {
    pub jobs: Vec<InternalJob>,
    pub total: i64,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum ServerState {
    Stopped,
    Starting,
    Running,
    Stopping,
    Error,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ServerStatus {
    pub state: ServerState,
    pub mcp_port: u16,
    pub uptime_sec: Option<f64>,
    pub version: Option<String>,
    pub ytdlp_version: Option<String>,
    pub ffmpeg_version: Option<String>,
    pub active_jobs: i64,
    pub last_error: Option<String>,
}

impl ServerStatus {
    pub fn stopped(mcp_port: u16) -> Self {
        Self {
            state: ServerState::Stopped,
            mcp_port,
            uptime_sec: None,
            version: None,
            ytdlp_version: None,
            ffmpeg_version: None,
            active_jobs: 0,
            last_error: None,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct McpSnippets {
    pub claude_code: String,
    pub cursor: String,
    pub agy: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct McpConnectionInfo {
    pub url: String,
    pub port: u16,
    pub token: String,
    pub token_rotated_at: String,
    pub snippets: McpSnippets,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AccountAddInput {
    pub label: String,
    pub handle: String,
    pub username: String,
    pub password: String,
    pub totp_seed: Option<String>,
    #[serde(default = "default_posting_mode")]
    pub posting_mode: String,
    #[serde(default = "default_cooldown_minutes")]
    pub cooldown_minutes: i64,
    #[serde(default = "default_daily_cap")]
    pub daily_cap: i64,
    pub style_hint: Option<String>,
}

fn default_reframe_mode() -> String {
    "original".to_string()
}

fn default_posting_mode() -> String {
    "approval_required".to_string()
}

fn default_cooldown_minutes() -> i64 {
    15
}

fn default_daily_cap() -> i64 {
    5
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AccountUpdateInput {
    pub account_id: String,
    pub label: Option<String>,
    pub handle: Option<String>,
    pub posting_mode: Option<String>,
    pub cooldown_minutes: Option<i64>,
    pub daily_cap: Option<i64>,
    pub style_hint: Option<String>,
    pub status: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OkResult {
    pub ok: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TestLoginResult {
    pub ok: bool,
    pub status: String,
    pub handle: Option<String>,
    pub challenge: Option<serde_json::Value>,
    pub error: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChallengeSubmitResult {
    pub ok: bool,
    pub status: String,
    pub message: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct YtDlpUpdateCheck {
    pub current_version: Option<String>,
    pub latest_version: Option<String>,
    pub update_available: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct YtDlpUpdateResult {
    pub updated: bool,
    pub version: String,
    pub sha256: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DiagnosticsExport {
    pub path: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LogLine {
    pub ts: String,
    pub level: String,
    pub logger: String,
    pub message: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AppSettings {
    pub mcp_port: u16,
}

impl Default for AppSettings {
    fn default() -> Self {
        Self {
            mcp_port: DEFAULT_MCP_PORT,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ErrorBody {
    pub code: String,
    pub message: String,
    #[serde(default)]
    pub details: serde_json::Value,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ErrorEnvelope {
    pub error: ErrorBody,
}

impl ErrorEnvelope {
    pub fn new(code: impl Into<String>, message: impl Into<String>) -> Self {
        Self {
            error: ErrorBody {
                code: code.into(),
                message: message.into(),
                details: serde_json::json!({}),
            },
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HealthResponse {
    pub status: String,
    pub version: String,
    pub mcp_port: u16,
    pub uptime_sec: f64,
    pub ytdlp_version: Option<String>,
    pub ffmpeg_version: Option<String>,
    pub active_jobs: i64,
}
