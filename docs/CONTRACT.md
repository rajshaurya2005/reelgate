# Insta-Agent Cross-Boundary Contract

This document freezes the interfaces between:
- **T2 (`sidecar/**`)**: Python 3.12 MCP Streamable HTTP server, Internal Control API, SQLite writer, media pipeline, and `instagrapi` uploader.
- **T3 (`src-tauri/**`, `frontend/**`)**: Tauri v2 Rust host (OS Keychain + AES-256-GCM vault, Vault Callback API, sidecar supervisor, tray, single-instance lock) and React + TypeScript dashboard UI.

Any breaking change to a schema, path, port default, header, error code, or IPC name requires updating this contract first and coordinating both sides.

---

## 1. Runtime Defaults & Boundaries

| Setting | Frozen Default | Notes |
|---|---|---|
| Posting mode | `approval_required` | Allowed values: `approval_required` \| `auto_post` (per account). |
| Instagram backend | `instagrapi` | Session-cached, `delay_range = [2, 5]`; full login only on `LoginRequired`. |
| Dev sidecar runtime | `uv` + Python 3.12 | `uv run --project sidecar python -m sidecar.main`. |
| Landscape / non-9:16 video | Upload as-is with warning | Reported in `inspect_video.warnings`; never auto-rejected solely for aspect ratio. |
| Window close behavior | Minimize to tray | Keeps MCP server alive; explicit "Quit Insta-Agent" menu item stops sidecar and exits. |
| Default MCP port | `38471` | Configurable via Tauri UI; host emits `http://127.0.0.1:<port>/mcp`. |
| Bind address (all loopback APIs) | `127.0.0.1` | Strictly IPv4 loopback. Never bind `0.0.0.0` or `::`. Never emit `localhost` in client snippets. |
| Internal / Vault callback ports | Ephemeral (`127.0.0.1:<port>`) | Bound on loopback only, protected by per-boot `X-Internal-Secret`. |
| Data directory permissions | `0700` | `vault.bin` mode `0600`; per-job temp dirs `<data_dir>/tmp/job_<ulid>/` mode `0700`. |
| Media duration bounds | `3` – `180` seconds | Outside bounds -> `MEDIA_UNSUPPORTED`. |
| Media output constraints | H.264 `yuv420p` (`-profile:v high -level 4.1`), AAC-LC (44.1/48 kHz), `-movflags +faststart`, `<= 1080x1920`, `<= 100 MB` | Cover extracted via `ffmpeg` to `cover.jpg`. |
| Account rate limits | `cooldown_minutes = 15`, `daily_cap = 5` | Per-account configurable; max 1 active upload per account, max 2 concurrent downloads/transcodes globally. |
| Caption constraints | `1..2200` chars, default `max_hashtags = 30` | Strip null bytes and ASCII control chars (except `\n`). |
| ID formats | `acc_<ulid>`, `job_<ulid>`, `chg_<ulid>` | Opaque, never derived from usernames or paths. |

**Security boundaries:**
- **Rust host** is sole owner and writer of `vault.bin` and the OS Keychain DEK (`service="com.insta-agent.vault"`, `account="master-dek"`).
- **Python sidecar** is sole writer of `jobs.db` and never writes credentials, TOTP seeds, or `ig_session_json` to disk.
- **AI MCP clients** only ever see opaque `account_id`, video metadata, and sanitized job status—never credentials, sessions, cookies, `internal_secret`, or local filesystem paths.
- **Log redaction** (both Rust and Python): strip `Authorization`, `X-Internal-Secret`, passwords, `totp_seed`, cookies, `sessionid`, and `authorization_data` from logs, diagnostics exports, and error messages.

---

## 2. Sidecar Stdin Bootstrap JSON

On spawn, Rust opens `stdin`/`stdout`/`stderr` pipes, launches the sidecar in its own process group, writes **one single-line JSON object followed by `\n`**, flushes, and **keeps `stdin` open** for the lifetime of the process.

**Zero secrets may be passed in `argv` or environment variables.**

```json
{
  "internal_secret": "<256-bit random URL-safe string>",
  "internal_port": 51420,
  "mcp_port": 38471,
  "vault_callback_url": "http://127.0.0.1:51419",
  "data_dir": "/Users/alice/Library/Application Support/com.insta-agent.app",
  "ffmpeg_path": "/path/to/ffmpeg",
  "ffprobe_path": "/path/to/ffprobe",
  "ytdlp_path": "/path/to/yt-dlp"
}
```

| Field | Type | Required | Description |
|---|---|---|---|
| `internal_secret` | `string` | Yes | Per-boot 256-bit secret sent as `X-Internal-Secret` in both directions. |
| `internal_port` | `integer` | Yes | TCP port (`1..65535`) on `127.0.0.1` for the sidecar Internal Control API. |
| `mcp_port` | `integer` | Yes | TCP port (`1..65535`) on `127.0.0.1` for the MCP Streamable HTTP endpoint. |
| `vault_callback_url` | `string` | Yes | Base URL of Rust's loopback Vault Callback API (no trailing slash). |
| `data_dir` | `string` | Yes | Absolute path to app data directory (`0700`). Sidecar uses `<data_dir>/jobs.db` and `<data_dir>/tmp/job_<ulid>/`. |
| `ffmpeg_path` | `string` | Yes | Absolute path to `ffmpeg` executable. |
| `ffprobe_path` | `string` | Yes | Absolute path to `ffprobe` executable. |
| `ytdlp_path` | `string` | Yes | Absolute path to `yt-dlp` executable. |

**Startup & watchdog rules:**
1. Sidecar reads the single bootstrap line from `stdin` before binding listeners.
2. Sidecar spawns a daemon thread blocked reading `stdin`; on EOF (parent crash / `SIGKILL`), it exits immediately via `os._exit(0)`.
3. Sidecar fetches the current MCP Bearer token via `GET {vault_callback_url}/vault/mcp-token` and holds it in memory only.
4. Sidecar reconciles any leftover `downloading`/`transcoding` jobs to `failed` (`INTERRUPTED_BY_RESTART`) and sweeps orphaned `<data_dir>/tmp/job_*` dirs on boot.
5. Rust polls `GET http://127.0.0.1:{internal_port}/internal/health` every 200ms (10s timeout) before marking status `running`, then heartbeats every 10s (auto-restart backoff, max 3 retries).
6. Shutdown order: Rust calls `POST /internal/shutdown` -> closes `stdin` -> `SIGTERM` -> 3s grace -> `SIGKILL` to process group.

---

## 3. Internal Control API (Python Sidecar)

- **Base URL**: `http://127.0.0.1:<internal_port>`
- **Auth**: Required header `X-Internal-Secret: <internal_secret>` on every endpoint (verified via `hmac.compare_digest`). Missing/invalid returns `401`.
- **Format**: `application/json` (except SSE `GET /internal/events`).
- **Error envelope**:
  ```json
  { "error": { "code": "STRING", "message": "STRING", "details": {} } }
  ```

### Shared Internal Types

**`AccountMeta`**:
```json
{
  "account_id": "acc_01J...",
  "label": "Main Page",
  "handle": "@example_handle",
  "status": "ready",
  "posting_mode": "approval_required",
  "cooldown_minutes": 15,
  "daily_cap": 5,
  "daily_used": 1,
  "daily_remaining": 4,
  "cooldown_until": null,
  "style_hint": null,
  "last_login_at": "2026-01-01T12:00:00Z",
  "last_error": null,
  "created_at": "2026-01-01T10:00:00Z",
  "updated_at": "2026-01-01T12:00:00Z"
}
```
Allowed `status`: `ready` | `needs_auth` | `challenge_required` | `rate_limited` | `disabled`.

**`InternalJob`**:
```json
{
  "job_id": "job_01J...",
  "account_id": "acc_01J...",
  "idempotency_key": "req-abc12345",
  "video_id": "dQw4w9WgXcQ",
  "canonical_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
  "title": "Example Title",
  "caption": "Caption text #reels",
  "cover_timestamp_sec": null,
  "force_repost": false,
  "approval_required": true,
  "status": "awaiting_approval",
  "progress_pct": 60,
  "warnings": [],
  "local_video_path": "/.../tmp/job_01J.../reel.mp4",
  "local_cover_path": "/.../tmp/job_01J.../cover.jpg",
  "ig_media_id": null,
  "ig_permalink": null,
  "error_code": null,
  "error_message": null,
  "created_at": "2026-01-01T12:00:00Z",
  "updated_at": "2026-01-01T12:01:00Z"
}
```
Allowed `status`: `queued` | `downloading` | `transcoding` | `awaiting_approval` | `uploading` | `succeeded` | `failed` | `rejected` | `cancelled`.

> `local_video_path` and `local_cover_path` exist **only** on the Internal Control API / SSE events (for Tauri's `convertFileSrc` preview scoped to `tmp/`). They must **never** appear on MCP responses.

### Endpoints

| Method & Path | Request Body | Response Body (`200` unless noted) |
|---|---|---|
| `GET /internal/health` | — | `{ "status": "ok", "version": "0.1.0", "mcp_port": 38471, "uptime_sec": 42.1, "ytdlp_version": "2026.xx.xx", "ffmpeg_version": "7.x", "active_jobs": 0 }` |
| `POST /internal/shutdown` | — | `{ "status": "shutting_down", "drained_jobs": 0 }` — stops accepting MCP requests, marks in-flight non-uploading jobs `failed` (`INTERRUPTED_BY_RESTART`), drains up to 5s, exits. |
| `POST /internal/token` | `{ "mcp_token": "string" }` | `{ "ok": true }` — atomically replaces in-memory MCP token; old token is revoked immediately (`401`). |
| `GET /internal/accounts` | — | `{ "accounts": [AccountMeta] }` |
| `POST /internal/accounts` | `{ "account_id": "acc_01...", "label": "string", "handle": "string", "posting_mode": "approval_required\|auto_post", "cooldown_minutes": 15, "daily_cap": 5, "style_hint": "string\|null" }` | `201`: `{ "account": AccountMeta }` — Rust stores secrets in `vault.bin` first under `account_id`; no secrets are sent here. |
| `PATCH /internal/accounts/{account_id}` | `{ "label"?: "string", "handle"?: "string", "posting_mode"?: "string", "cooldown_minutes"?: int, "daily_cap"?: int, "style_hint"?: "string\|null", "status"?: "ready\|disabled" }` | `{ "account": AccountMeta }` (`404` if missing). |
| `DELETE /internal/accounts/{account_id}` | — | `{ "ok": true, "account_id": "acc_01...", "cancelled_jobs": 0 }` (`404` if missing). |
| `POST /internal/accounts/{account_id}/test-login` | — | `{ "ok": true, "status": "ready\|challenge_required\|needs_auth", "handle": "@...", "challenge": { ... }\|null, "error": "string\|null" }` — leases creds via Vault Callback API, persists refreshed session if changed. |
| `POST /internal/accounts/{account_id}/challenge` | `{ "code"?: "string", "action"?: "resend\|continue\|cancel" }` | `{ "ok": true, "status": "ready\|challenge_required\|needs_auth", "message": "string\|null" }` |
| `GET /internal/jobs` | Query: `account_id?`, `status?`, `limit?` (default `50`, max `200`), `offset?` (default `0`) | `{ "jobs": [InternalJob], "total": 12 }` |
| `GET /internal/jobs/{job_id}` | — | `{ "job": InternalJob }` (`404` if missing). |
| `POST /internal/jobs/{job_id}/approve` | `{ "caption"?: "string" }` | `{ "job": InternalJob }` (`409` if not `awaiting_approval`; `400` if `caption` invalid). Re-validates caption if provided, transitions to `uploading` (or queued behind account lock). |
| `POST /internal/jobs/{job_id}/reject` | `{ "reason"?: "string" }` | `{ "job": InternalJob }` (`409` if not `awaiting_approval`). Transitions to `rejected`, deletes temp dir, records audit entry. |
| `POST /internal/jobs/{job_id}/cancel` | — | `{ "job": InternalJob }` (`409` if `uploading` or terminal). Kills subprocess group if active, deletes temp dir. |
| `GET /internal/events` | — | SSE stream (`Content-Type: text/event-stream`, keepalive `: ping\n\n` every 15s). See event names below. |
| `POST /internal/binaries` | `{ "ytdlp_path": "string" }` | `{ "ok": true, "ytdlp_path": "string", "ytdlp_version": "string" }` — hot-updates `yt-dlp` path after updater swap. |

### SSE Events (`GET /internal/events`)

| SSE `event:` | JSON `data:` Payload |
|---|---|
| `job:updated` | `{ "job": InternalJob }` |
| `approval:created` | `{ "job_id": "job_01...", "account_id": "acc_01...", "canonical_url": "string", "title": "string", "caption": "string", "local_video_path": "string", "local_cover_path": "string\|null", "warnings": ["string"], "created_at": "ISO8601" }` |
| `account:challenge_required` | `{ "challenge_id": "chg_01...", "account_id": "acc_01...", "challenge_type": "totp\|sms\|email\|checkpoint_url\|unknown", "message": "string", "expires_at": "ISO8601" }` |
| `log:line` | `{ "ts": "ISO8601", "level": "DEBUG\|INFO\|WARNING\|ERROR", "logger": "string", "message": "string" }` |

---

## 4. Rust Vault Callback API

Hosted by the Tauri Rust host on `127.0.0.1:<vault_port>` (base URL passed as `vault_callback_url` in stdin bootstrap).

- **Auth**: Required header `X-Internal-Secret: <internal_secret>` (constant-time compare). Missing/invalid returns `401`.
- **Vault storage**: AES-256-GCM encrypted `<data_dir>/vault.bin` (mode `0600`), random 96-bit nonce per write, atomic `tmp -> fsync -> rename`.

| Method & Path | Request Body | Response Body | Error Codes |
|---|---|---|---|
| `POST /vault/lease` | `{ "account_id": "acc_01..." }` | `200`: `{ "username": "string", "password": "string", "totp_seed": "string\|null", "ig_session_json": "string\|null", "version": 3 }` | `401`, `404` |
| `PUT /vault/session/{account_id}` | `{ "ig_session_json": "string", "expected_version": 3 }` | `200`: `{ "version": 4 }` | `401`, `404`, `409` (version mismatch; sidecar re-leases and retries once) |
| `GET /vault/mcp-token` | — | `200`: `{ "mcp_token": "string" }` | `401` |

---

## 5. MCP Streamable HTTP Contract

- **Endpoint**: `http://127.0.0.1:<mcp_port>/mcp`
- **Protocol versions**: `2025-03-26`, `2025-06-18`
- **Mode**: **Stateless Streamable HTTP** (`stateless_http=True`). No persistent `Mcp-Session-Id` is required across sidecar restarts.
- **SDK decision note**: T2 may pin either the official `mcp>=1.9.0` SDK or standalone `fastmcp>=3` (jlowin's package—not the frozen FastMCP 1.0 bundled in `mcp`). T2 must choose whichever cleanly satisfies stateless Streamable HTTP, `Host`/`Origin`/`MCP-Protocol-Version` checks, `instructions`, tool `annotations`, `outputSchema` + `structuredContent` + JSON text fallback, and record the pinned version in `sidecar/pyproject.toml` and `sidecar/uv.lock`.

### Transport Security Middleware (Exact Order)
1. **`Host` validation**: Require `Host` strictly in `{ "127.0.0.1:<mcp_port>", "localhost:<mcp_port>" }`; else `403 Forbidden`.
2. **`Origin` rejection**: If any `Origin` header is present, reject with `403 Forbidden` (browser cross-origin / DNS-rebinding defense).
3. **Bearer auth**: Require `Authorization: Bearer <token>` matched via `hmac.compare_digest` against the in-memory `mcp_token`. Missing/invalid returns `401 Unauthorized` with `WWW-Authenticate: Bearer`.
4. **`MCP-Protocol-Version` validation**: If present and not in `{ "2025-03-26", "2025-06-18" }`, return `400 Bad Request`.

### Server `instructions`
Set at the server level (individual tool descriptions must **not** contain imperative behavioral directives like "always do X" or "you must call Y first"):

```
Insta-Agent manages Instagram Reels publishing from YouTube video URLs through a local approval-gated desktop app. Typical workflow: call list_accounts to discover valid account_id values and their status/daily_remaining, call inspect_video to verify compatibility and duplicate status before submission, call submit_reel with a unique idempotency_key (8-128 chars) to enqueue a job asynchronously, and poll get_job_status or list_jobs to track progress. Use cancel_job to stop a job that has not started uploading. Local filesystem paths and account credentials are never exposed.
```

### YouTube URL Allowlist & Canonicalization
- Require `https://` scheme.
- Parsed hostname strictly in `{ "youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be" }`.
- Extract valid 11-character video ID matching `^[A-Za-z0-9_-]{11}$` (supports `/watch?v=<id>`, `/shorts/<id>`, `youtu.be/<id>`).
- Canonical URL: `https://www.youtube.com/watch?v=<video_id>`.
- Reject playlists without video ID, `file://`, loopback/RFC1918 IPs, other hosts, and redirects to non-YouTube domains with `INVALID_URL`.

### Output & Error Format Rules
- Every tool response sets **both** `structuredContent` (matching `outputSchema`) **and** `content: [{ "type": "text", "text": "<JSON string>" }]` fallback.
- Errors return MCP tool errors (`isError: true`), never HTTP 500 HTML bodies:
  ```json
  {
    "error": {
      "code": "RATE_LIMITED",
      "message": "Account acc_01J... is in cooldown.",
      "retry_after_sec": 420
    }
  }
  ```

### Standard Error Codes

| Code | Meaning |
|---|---|
| `INVALID_URL` | Non-YouTube, non-HTTPS, playlist-only, SSRF-blocked, or malformed video ID. |
| `ACCOUNT_NOT_FOUND` | Unknown `account_id`. |
| `ACCOUNT_NOT_READY` | Account is `disabled`, `needs_auth`, or `challenge_required` (resolve in Tauri UI). |
| `DUPLICATE_CONTENT` | `(account_id, video_id)` already posted or in-flight with `force_repost=false`. |
| `IDEMPOTENCY_CONFLICT` | `idempotency_key` reused with different payload (`account_id`, `video_id`, `caption`, `cover_timestamp_sec`, or `force_repost`). |
| `RATE_LIMITED` | Account in cooldown or daily quota exhausted (include `retry_after_sec`). |
| `MEDIA_UNSUPPORTED` | Duration `<3s` or `>180s`, private/age-gated/unavailable, exceeds size limit, or unconvertible format. |
| `CAPTION_INVALID` | Empty, `>2200` chars, control chars, or exceeds hashtag limit. |
| `JOB_NOT_CANCELLABLE` | Job is already `uploading` or in a terminal state (`succeeded`, `failed`, `rejected`, `cancelled`). |
| `IG_CHALLENGE_REQUIRED` | Instagram requested 2FA or checkpoint verification (resolve in Tauri UI). |
| `IG_UPLOAD_FAILED` | Upstream Instagram upload error (sanitized message; diagnostics in Tauri UI). |

### Tool Definitions (All 6 Tools)

#### 1. `list_accounts`
- **Description**: `List configured Instagram accounts with opaque account_id, handle, status, posting mode, cooldown, and remaining daily quota. Does not return credentials or session data.`
- **Annotations**: `{ "title": "List Instagram Accounts", "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true, "openWorldHint": false }`
- **Input Schema**:
  ```json
  { "type": "object", "properties": {}, "additionalProperties": false }
  ```
- **Output Schema**:
  ```json
  {
    "type": "object",
    "required": ["accounts"],
    "properties": {
      "accounts": {
        "type": "array",
        "items": {
          "type": "object",
          "required": ["account_id", "label", "handle", "status", "posting_mode", "style_hint", "cooldown_until", "daily_remaining"],
          "properties": {
            "account_id": { "type": "string" },
            "label": { "type": "string" },
            "handle": { "type": "string" },
            "status": { "type": "string", "enum": ["ready", "needs_auth", "challenge_required", "rate_limited", "disabled"] },
            "posting_mode": { "type": "string", "enum": ["approval_required", "auto_post"] },
            "style_hint": { "type": ["string", "null"] },
            "cooldown_until": { "type": ["string", "null"], "format": "date-time" },
            "daily_remaining": { "type": "integer", "minimum": 0 }
          },
          "additionalProperties": false
        }
      }
    },
    "additionalProperties": false
  }
  ```

#### 2. `inspect_video`
- **Description**: `Fetch metadata for a YouTube video URL without downloading media or creating a job. Returns canonical URL, duration, dimensions, aspect ratio, Reel compatibility, warnings, and accounts where the video was already posted or is in-flight.`
- **Annotations**: `{ "title": "Inspect YouTube Video", "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true, "openWorldHint": true }`
- **Input Schema**:
  ```json
  {
    "type": "object",
    "required": ["youtube_url"],
    "properties": {
      "youtube_url": { "type": "string", "description": "HTTPS YouTube video URL (watch, shorts, or youtu.be)." }
    },
    "additionalProperties": false
  }
  ```
- **Output Schema**:
  ```json
  {
    "type": "object",
    "required": ["video_id", "canonical_url", "title", "duration_sec", "width", "height", "aspect_ratio", "reel_compatible", "warnings", "already_posted_accounts"],
    "properties": {
      "video_id": { "type": "string", "pattern": "^[A-Za-z0-9_-]{11}$" },
      "canonical_url": { "type": "string" },
      "title": { "type": "string" },
      "duration_sec": { "type": "number", "minimum": 0 },
      "width": { "type": "integer", "minimum": 0 },
      "height": { "type": "integer", "minimum": 0 },
      "aspect_ratio": { "type": "string" },
      "reel_compatible": { "type": "boolean" },
      "warnings": { "type": "array", "items": { "type": "string" } },
      "already_posted_accounts": { "type": "array", "items": { "type": "string" } }
    },
    "additionalProperties": false
  }
  ```

#### 3. `submit_reel`
- **Description**: `Enqueue an Instagram Reel publishing job for a YouTube video asynchronously and return immediately with job_id and initial status. Does not wait for download, transcoding, approval, or upload; use get_job_status to poll progress.`
- **Annotations**: `{ "title": "Submit Reel Job", "readOnlyHint": false, "destructiveHint": false, "idempotentHint": true, "openWorldHint": true }`
- **Input Schema**:
  ```json
  {
    "type": "object",
    "required": ["account_id", "youtube_url", "caption", "idempotency_key"],
    "properties": {
      "account_id": { "type": "string", "description": "Opaque account ID from list_accounts." },
      "youtube_url": { "type": "string", "description": "HTTPS YouTube video URL (watch, shorts, or youtu.be)." },
      "caption": { "type": "string", "minLength": 1, "maxLength": 2200, "description": "Instagram Reel caption (1..2200 chars)." },
      "idempotency_key": { "type": "string", "minLength": 8, "maxLength": 128, "description": "Caller-generated unique key for safe retries." },
      "cover_timestamp_sec": { "type": "number", "minimum": 0, "description": "Optional cover frame timestamp in seconds." },
      "force_repost": { "type": "boolean", "default": false, "description": "If true, bypass duplicate check and force the approval gate." }
    },
    "additionalProperties": false
  }
  ```
- **Output Schema**:
  ```json
  {
    "type": "object",
    "required": ["job_id", "status", "approval_required", "canonical_url", "deduplicated"],
    "properties": {
      "job_id": { "type": "string" },
      "status": { "type": "string", "enum": ["queued", "awaiting_approval", "duplicate"] },
      "approval_required": { "type": "boolean" },
      "canonical_url": { "type": "string" },
      "deduplicated": { "type": "boolean" }
    },
    "additionalProperties": false
  }
  ```

#### 4. `get_job_status`
- **Description**: `Fetch the current status, progress, Instagram permalink, and sanitized error details for a single job by job_id. Does not return local filesystem paths.`
- **Annotations**: `{ "title": "Get Job Status", "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true, "openWorldHint": false }`
- **Input Schema**:
  ```json
  {
    "type": "object",
    "required": ["job_id"],
    "properties": {
      "job_id": { "type": "string", "description": "Job ID returned by submit_reel or list_jobs." }
    },
    "additionalProperties": false
  }
  ```
- **Output Schema** (reused as item schema in `list_jobs`):
  ```json
  {
    "type": "object",
    "required": ["job_id", "account_id", "canonical_url", "status", "progress_pct", "ig_media_id", "ig_permalink", "error_code", "error_message", "created_at", "updated_at"],
    "properties": {
      "job_id": { "type": "string" },
      "account_id": { "type": "string" },
      "canonical_url": { "type": "string" },
      "status": { "type": "string", "enum": ["queued", "downloading", "transcoding", "awaiting_approval", "uploading", "succeeded", "failed", "rejected", "cancelled"] },
      "progress_pct": { "type": "integer", "minimum": 0, "maximum": 100 },
      "ig_media_id": { "type": ["string", "null"] },
      "ig_permalink": { "type": ["string", "null"] },
      "error_code": { "type": ["string", "null"] },
      "error_message": { "type": ["string", "null"] },
      "created_at": { "type": "string", "format": "date-time" },
      "updated_at": { "type": "string", "format": "date-time" }
    },
    "additionalProperties": false
  }
  ```

#### 5. `list_jobs`
- **Description**: `List recent Reel jobs filtered by optional account_id and status, newest first. Does not return local filesystem paths or media binaries.`
- **Annotations**: `{ "title": "List Reel Jobs", "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true, "openWorldHint": false }`
- **Input Schema**:
  ```json
  {
    "type": "object",
    "properties": {
      "account_id": { "type": "string", "description": "Filter by opaque account_id." },
      "status": { "type": "string", "enum": ["queued", "downloading", "transcoding", "awaiting_approval", "uploading", "succeeded", "failed", "rejected", "cancelled"], "description": "Filter by job status." },
      "limit": { "type": "integer", "minimum": 1, "maximum": 50, "default": 20, "description": "Maximum number of jobs returned (1..50)." }
    },
    "additionalProperties": false
  }
  ```
- **Output Schema**:
  ```json
  {
    "type": "object",
    "required": ["jobs"],
    "properties": {
      "jobs": {
        "type": "array",
        "items": { "$ref": "#/$defs/job_status" }
      }
    },
    "additionalProperties": false
  }
  ```
  (At runtime, inline the `get_job_status` object schema or include `$defs.job_status` cleanly for strict JSON Schema validator compatibility.)

#### 6. `cancel_job`
- **Description**: `Cancel a job that has not yet entered uploading or a terminal state and remove its temporary media directory. Jobs already uploading or completed cannot be cancelled.`
- **Annotations**: `{ "title": "Cancel Reel Job", "readOnlyHint": false, "destructiveHint": true, "idempotentHint": true, "openWorldHint": false }`
- **Input Schema**:
  ```json
  {
    "type": "object",
    "required": ["job_id"],
    "properties": {
      "job_id": { "type": "string", "description": "Job ID to cancel." }
    },
    "additionalProperties": false
  }
  ```
- **Output Schema**:
  ```json
  {
    "type": "object",
    "required": ["job_id", "status", "cancelled"],
    "properties": {
      "job_id": { "type": "string" },
      "status": { "type": "string", "const": "cancelled" },
      "cancelled": { "type": "boolean" }
    },
    "additionalProperties": false
  }
  ```

---

## 6. SQLite `jobs.db` Schema Contract

- **Path**: `<data_dir>/jobs.db`
- **Sole writer**: Python sidecar (`PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000; PRAGMA synchronous=NORMAL; PRAGMA foreign_keys=ON;`, write transactions via `BEGIN IMMEDIATE`).
- **Rust fallback**: When sidecar is stopped, Rust opens read-only via SQLite URI `file:<data_dir>/jobs.db?mode=ro`. Rust never writes to `jobs.db`.

```sql
CREATE TABLE IF NOT EXISTS accounts_meta (
    account_id        TEXT PRIMARY KEY,
    label             TEXT NOT NULL,
    handle            TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'needs_auth'
                      CHECK (status IN ('ready', 'needs_auth', 'challenge_required', 'rate_limited', 'disabled')),
    posting_mode      TEXT NOT NULL DEFAULT 'approval_required'
                      CHECK (posting_mode IN ('approval_required', 'auto_post')),
    cooldown_minutes  INTEGER NOT NULL DEFAULT 15 CHECK (cooldown_minutes >= 0),
    daily_cap         INTEGER NOT NULL DEFAULT 5 CHECK (daily_cap >= 1),
    style_hint        TEXT,
    last_login_at     TEXT,
    last_error        TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    job_id               TEXT PRIMARY KEY,
    account_id           TEXT NOT NULL REFERENCES accounts_meta(account_id) ON DELETE CASCADE,
    idempotency_key      TEXT NOT NULL UNIQUE,
    request_hash         TEXT NOT NULL,
    video_id             TEXT NOT NULL,
    canonical_url        TEXT NOT NULL,
    title                TEXT,
    caption              TEXT NOT NULL,
    cover_timestamp_sec  REAL,
    force_repost         INTEGER NOT NULL DEFAULT 0 CHECK (force_repost IN (0, 1)),
    approval_required    INTEGER NOT NULL DEFAULT 1 CHECK (approval_required IN (0, 1)),
    status               TEXT NOT NULL
                         CHECK (status IN (
                             'queued', 'downloading', 'transcoding',
                             'awaiting_approval', 'uploading',
                             'succeeded', 'failed', 'rejected', 'cancelled'
                         )),
    progress_pct         INTEGER NOT NULL DEFAULT 0 CHECK (progress_pct BETWEEN 0 AND 100),
    warnings_json        TEXT NOT NULL DEFAULT '[]',
    local_video_path     TEXT,
    local_cover_path     TEXT,
    ig_media_id          TEXT,
    ig_permalink         TEXT,
    error_code           TEXT,
    error_message        TEXT,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_active_dedup
    ON jobs(account_id, video_id)
    WHERE force_repost = 0 AND status NOT IN ('failed', 'rejected', 'cancelled');

CREATE INDEX IF NOT EXISTS idx_jobs_account_status_created
    ON jobs(account_id, status, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_jobs_status_created
    ON jobs(status, created_at DESC);

CREATE TABLE IF NOT EXISTS rate_limits (
    account_id           TEXT PRIMARY KEY REFERENCES accounts_meta(account_id) ON DELETE CASCADE,
    cooldown_until       TEXT,
    daily_window_date    TEXT NOT NULL,
    daily_count          INTEGER NOT NULL DEFAULT 0 CHECK (daily_count >= 0),
    consecutive_failures INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_failures >= 0),
    last_post_at         TEXT,
    updated_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    actor       TEXT NOT NULL,
    event_type  TEXT NOT NULL,
    account_id  TEXT,
    job_id      TEXT,
    details_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_audit_log_ts
    ON audit_log(ts DESC);

CREATE INDEX IF NOT EXISTS idx_audit_log_job_id
    ON audit_log(job_id) WHERE job_id IS NOT NULL;
```

**Notes:**
- `request_hash` is the SHA-256 hex digest of canonical JSON `{ account_id, video_id, caption, cover_timestamp_sec, force_repost }`. On `idempotency_key` collision: matching `request_hash` returns the existing job (`deduplicated: true`); mismatched hash returns `IDEMPOTENCY_CONFLICT`.
- All timestamps are ISO-8601 UTC (`YYYY-MM-DDTHH:MM:SSZ` or with fractional seconds).

---

## 7. Tauri IPC Commands & Events

### Commands (`invoke(...)`)

| Category | Command Name | Arguments | Returns |
|---|---|---|---|
| Lifecycle | `server_start` | `{ port?: number }` | `ServerStatus` |
| Lifecycle | `server_stop` | — | `ServerStatus` |
| Lifecycle | `server_restart` | — | `ServerStatus` |
| Lifecycle | `server_status` | — | `ServerStatus` |
| Lifecycle | `set_server_port` | `{ port: number }` | `ServerStatus` |
| Auth / Snippets | `get_mcp_connection_info` | — | `{ url, port, token, token_rotated_at, snippets: { claude_code, cursor, agy } }` |
| Auth / Snippets | `rotate_mcp_token` | — | `{ url, port, token, token_rotated_at, snippets: { claude_code, cursor, agy } }` |
| Vault / Accounts | `list_accounts` | — | `AccountMeta[]` |
| Vault / Accounts | `account_add` | `{ label, handle, username, password, totp_seed?, posting_mode, cooldown_minutes, daily_cap, style_hint? }` | `AccountMeta` |
| Vault / Accounts | `account_update_settings` | `{ account_id, label?, handle?, posting_mode?, cooldown_minutes?, daily_cap?, style_hint?, status? }` | `AccountMeta` |
| Vault / Accounts | `account_delete` | `{ account_id }` | `{ ok: boolean }` |
| Vault / Accounts | `account_test_login` | `{ account_id }` | `{ ok, status, handle?, challenge?, error? }` |
| Vault / Accounts | `account_submit_challenge` | `{ account_id, code?, action? }` | `{ ok, status, message? }` |
| Jobs / Approvals | `list_jobs` | `{ account_id?, status?, limit?, offset? }` | `{ jobs: InternalJob[], total: number }` |
| Jobs / Approvals | `get_job` | `{ job_id }` | `InternalJob` |
| Jobs / Approvals | `approve_job` | `{ job_id, edited_caption? }` | `InternalJob` |
| Jobs / Approvals | `reject_job` | `{ job_id, reason? }` | `InternalJob` |
| Jobs / Approvals | `cancel_job` | `{ job_id }` | `InternalJob` |
| Maintenance | `check_ytdlp_update` | — | `{ current_version, latest_version, update_available }` |
| Maintenance | `update_ytdlp` | — | `{ updated, version, sha256 }` |
| Maintenance | `export_diagnostics` | — | `{ path: string }` (redacted) |

**`ServerStatus`**:
```json
{
  "state": "stopped",
  "mcp_port": 38471,
  "uptime_sec": null,
  "version": null,
  "ytdlp_version": null,
  "ffmpeg_version": null,
  "active_jobs": 0,
  "last_error": null
}
```
Allowed `state`: `stopped` | `starting` | `running` | `stopping` | `error`.

### Events Pushed to UI (`listen(...)`)

| Event Name | Payload |
|---|---|
| `sidecar:status` | `ServerStatus` |
| `job:updated` | `{ job: InternalJob }` |
| `approval:created` | Same payload as SSE `approval:created` |
| `account:challenge_required` | Same payload as SSE `account:challenge_required` |
| `log:line` | Same payload as SSE `log:line` |

---

## 8. MCP Client Configuration Snippets

Replace `<PORT>` (default `38471`) and `<MCP_TOKEN>` with values from the Tauri **Overview & MCP Setup** tab. Always use `127.0.0.1` (never `localhost`).

### Claude Code
```bash
claude mcp add --transport http insta-agent http://127.0.0.1:<PORT>/mcp \
  --header "Authorization: Bearer <MCP_TOKEN>"
```

### Cursor (`.cursor/mcp.json`)
```json
{
  "mcpServers": {
    "insta-agent": {
      "url": "http://127.0.0.1:<PORT>/mcp",
      "headers": {
        "Authorization": "Bearer <MCP_TOKEN>"
      }
    }
  }
}
```

### agy CLI (`mcp_config.json`)
```json
{
  "mcpServers": {
    "insta-agent": {
      "serverUrl": "http://127.0.0.1:<PORT>/mcp",
      "headers": {
        "Authorization": "Bearer <MCP_TOKEN>"
      }
    }
  }
}
```
