export type AccountStatus =
  | "ready"
  | "needs_auth"
  | "challenge_required"
  | "rate_limited"
  | "disabled";

export type PostingMode = "approval_required" | "auto_post";

export type ReframeMode = "original" | "center_crop" | "blur_pad";

export type JobStatus =
  | "queued"
  | "downloading"
  | "transcoding"
  | "awaiting_approval"
  | "scheduled"
  | "uploading"
  | "succeeded"
  | "failed"
  | "rejected"
  | "cancelled";

export type ServerState =
  | "stopped"
  | "starting"
  | "running"
  | "stopping"
  | "error";

export interface AccountMeta {
  account_id: string;
  label: string;
  handle: string;
  status: AccountStatus;
  posting_mode: PostingMode;
  cooldown_minutes: number;
  daily_cap: number;
  daily_used: number;
  daily_remaining: number;
  cooldown_until: string | null;
  style_hint: string | null;
  last_login_at: string | null;
  last_error: string | null;
  created_at: string;
  updated_at: string;
}

export interface InternalJob {
  job_id: string;
  account_id: string;
  idempotency_key: string;
  video_id: string;
  canonical_url: string;
  title: string | null;
  caption: string;
  cover_timestamp_sec: number | null;
  clip_start_sec: number | null;
  clip_end_sec: number | null;
  reframe_mode: ReframeMode;
  scheduled_for: string | null;
  force_repost: boolean;
  approval_required: boolean;
  status: JobStatus;
  progress_pct: number;
  warnings: string[];
  local_video_path: string | null;
  local_cover_path: string | null;
  ig_media_id: string | null;
  ig_permalink: string | null;
  error_code: string | null;
  error_message: string | null;
  created_at: string;
  updated_at: string;
}

export interface JobsPage {
  jobs: InternalJob[];
  total: number;
}

export interface ServerStatus {
  state: ServerState;
  mcp_port: number;
  uptime_sec: number | null;
  version: string | null;
  ytdlp_version: string | null;
  ffmpeg_version: string | null;
  active_jobs: number;
  last_error: string | null;
}

export interface McpSnippets {
  claude_code: string;
  cursor: string;
  agy: string;
}

export interface McpConnectionInfo {
  url: string;
  port: number;
  token: string;
  token_rotated_at: string;
  snippets: McpSnippets;
}

export interface AccountAddInput {
  label: string;
  handle: string;
  username: string;
  password: string;
  totp_seed?: string;
  posting_mode: PostingMode;
  cooldown_minutes: number;
  daily_cap: number;
  style_hint?: string;
}

export interface AccountUpdateInput {
  account_id: string;
  label?: string;
  handle?: string;
  posting_mode?: PostingMode;
  cooldown_minutes?: number;
  daily_cap?: number;
  style_hint?: string;
  status?: "ready" | "disabled";
}

export interface TestLoginResult {
  ok: boolean;
  status: string;
  handle?: string | null;
  challenge?: Record<string, unknown> | null;
  error?: string | null;
}

export interface ChallengeSubmitResult {
  ok: boolean;
  status: string;
  message?: string | null;
}

export interface YtDlpUpdateCheck {
  current_version: string | null;
  latest_version: string | null;
  update_available: boolean;
}

export interface YtDlpUpdateResult {
  updated: boolean;
  version: string;
  sha256: string;
}

export interface DiagnosticsExport {
  path: string;
}

export interface LogLine {
  ts: string;
  level: string;
  logger: string;
  message: string;
}

export interface ApprovalCreatedEvent {
  job_id: string;
  account_id: string;
  canonical_url: string;
  title: string;
  caption: string;
  local_video_path: string;
  local_cover_path: string | null;
  warnings: string[];
  created_at: string;
}

export interface ChallengeRequiredEvent {
  challenge_id: string;
  account_id: string;
  challenge_type: "totp" | "sms" | "email" | "checkpoint_url" | "unknown";
  message: string;
  expires_at: string;
}

export type TabId = "overview" | "accounts" | "approvals" | "jobs" | "logs";
