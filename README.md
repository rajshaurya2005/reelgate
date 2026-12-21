<div align="center">

<p align="center"><img src="assets/logo.svg" alt="reelgate logo" width="96" height="96"></p>

# reelgate

**Local Tauri v2 desktop dashboard and loopback MCP Streamable HTTP server for approval-gated Instagram Reels publishing from YouTube video URLs.**

[![CI](https://github.com/rajshaurya2005/reelgate/actions/workflows/ci.yml/badge.svg)](https://github.com/rajshaurya2005/reelgate/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![Tauri v2 / Rust](https://img.shields.io/badge/Tauri%20v2-Rust%202021-24C8DB?logo=tauri&logoColor=white)
![MCP Streamable HTTP](https://img.shields.io/badge/MCP-Streamable%20HTTP-0A0A0A)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

</div>

---

> [!WARNING]
> Plaintext credentials were committed in `config.py` at historical commit `17d2386`. Rotate affected Instagram passwords and see [SECURITY.md](SECURITY.md) for git-history purge steps.

## Key Features

- **Human-in-the-loop approval gate**: Default `approval_required` mode lets you preview transcoded Reels, pick a cover frame directly from the video scrubber, inspect warnings (including clip range and 9:16 reframe badges), edit captions, schedule future publishing, or reject before uploading.
- **YouTube clipping & 9:16 reframing**: Trim highlight clips (`clip_start_sec` / `clip_end_sec`, 3–180s) from long-form YouTube videos via `yt-dlp --download-sections` + frame-accurate `ffmpeg` trimming, and optionally reframe non-9:16 sources to `1080x1920` with `center_crop` or `blur_pad`.
- **Scheduled publishing**: Queue Reels for future UTC timestamps (`scheduled_for`, up to 30 days ahead) from MCP `submit_reel` or the Approvals dashboard, dispatched by a local sidecar background scheduler that respects per-account cooldowns, daily caps, and auth state.
- **Encrypted local credential vault**: OS Keychain master DEK protects AES-256-GCM encrypted `vault.bin` (`0600`). MCP clients never see credentials, TOTP seeds, session cookies, or local paths.
- **Strict loopback MCP server**: Stateless Streamable HTTP on `127.0.0.1:<port>/mcp` (default `38471`) with `Host` → `Origin` → Bearer token → `MCP-Protocol-Version` checks and instant token rotation.
- **Resilient media & upload pipeline**: HTTPS YouTube allowlist, `yt-dlp` downloads, `ffprobe`/`ffmpeg` H.264/AAC-LC transcoding, isolated `0700` temp workspaces, clip-aware deduplication, per-account locks, cooldowns, daily caps, and circuit breaker.
- **Desktop control plane & zero telemetry**: System tray lifecycle with focus-gated native OS notifications for new approvals and 2FA/checkpoint challenges, single-instance lock, live redacted SSE logs, 2FA/checkpoint modal, SHA-256 verified `yt-dlp` updates, and local-only SQLite WAL state (`jobs.db`).

## Quick Start

### Prerequisites

- **Python 3.12** and [`uv`](https://docs.astral.sh/uv/)
- **Node.js 24+** (20+ locally) and `npm`
- **Rust** stable toolchain (`rustup`) and Tauri v2 OS prerequisites
- **`ffmpeg` / `ffprobe`** and standalone **`yt-dlp`** (e.g. `brew install ffmpeg yt-dlp`)

### Install & Launch

```bash
uv sync --project sidecar --python 3.12 --group dev
npm --prefix frontend ci
npx --prefix frontend tauri dev
```

On first launch, add an Instagram account under **Accounts**, run **Test / Re-login**, and copy the MCP URL and Bearer token from **Overview & MCP Setup**.

## MCP Tool Reference

Endpoint: `http://127.0.0.1:<PORT>/mcp` (default `38471`). All tools return `structuredContent` + JSON text fallback and emit recoverable failures as structured MCP errors (`isError: true`).

| Tool | Read-Only | Purpose | Key Inputs |
|---|---|---|---|
| `list_accounts` | Yes | List accounts with opaque `account_id`, status, posting mode, cooldown, and daily quota. | — |
| `inspect_video` | Yes | Fetch YouTube metadata, Reel compatibility, warnings, and duplicate accounts without downloading. | `youtube_url` |
| `submit_reel` | No | Enqueue a Reel job asynchronously and return `job_id` and initial status. | `account_id`, `youtube_url`, `caption`, `idempotency_key`, `cover_timestamp_sec?`, `clip_start_sec?`, `clip_end_sec?`, `reframe_mode?`, `scheduled_for?`, `force_repost?` |
| `get_job_status` | Yes | Fetch progress, status (including `scheduled`), `scheduled_for`, Instagram permalink, and sanitized error details for one job. | `job_id` |
| `list_jobs` | Yes | List recent Reel jobs newest first, optionally filtered by account or status (including `scheduled`). | `account_id?`, `status?`, `limit?` |
| `cancel_job` | No (destructive) | Cancel a queued, processing, awaiting-approval, or scheduled job before upload begins and delete its temp directory. | `job_id` |

## Client Config Snippets

Replace `<PORT>` (default `38471`) and `<MCP_TOKEN>` with values from **Overview & MCP Setup**. Always use `127.0.0.1` (never `localhost`).

### Claude Code
```bash
claude mcp add --transport http reelgate http://127.0.0.1:<PORT>/mcp \
  --header "Authorization: Bearer <MCP_TOKEN>"
```

### Cursor (`.cursor/mcp.json`)
```json
{
  "mcpServers": {
    "reelgate": {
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
    "reelgate": {
      "serverUrl": "http://127.0.0.1:<PORT>/mcp",
      "headers": {
        "Authorization": "Bearer <MCP_TOKEN>"
      }
    }
  }
}
```

## Architecture & Development

- **`src-tauri/`** — Rust Tauri v2 host (Keychain/AES-256-GCM vault, Vault Callback API, sidecar supervisor, tray, `yt-dlp` updater, read-only SQLite fallback).
- **`frontend/`** — React 18 + TypeScript + Vite dashboard.
- **`sidecar/`** — Python 3.12 MCP server, Internal Control API/SSE bus, SQLite WAL writer, media pipeline, and `instagrapi` uploader.

For lint, typecheck, and test commands plus architecture guardrails, see [AGENTS.md](AGENTS.md) and [CONTRIBUTING.md](CONTRIBUTING.md). To build an optional standalone PyInstaller sidecar bundle:

```bash
./scripts/build_sidecar.sh aarch64-apple-darwin
# Intel macOS / Rosetta 2: arch -x86_64 ./scripts/build_sidecar.sh x86_64-apple-darwin
```

## Contributing, Security & License

- **Contributing**: [CONTRIBUTING.md](CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)
- **Security**: [SECURITY.md](SECURITY.md)
- **Changelog**: [CHANGELOG.md](CHANGELOG.md)
- **License**: [MIT](LICENSE) © 2026 Raj Shaurya
