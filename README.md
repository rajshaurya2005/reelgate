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
> **Security Notice — Rotate Exposed Credentials**
> Plaintext Instagram passwords were previously committed in `config.py` at commit `17d2386`. Although `config.py` has been removed from the working tree, it remains in git history until purged:
> 1. **Rotate passwords immediately** for every Instagram account previously listed in `config.py` (commit `17d2386`) and enable TOTP 2FA.
> 2. *(Optional, manual)* Purge `config.py` from history before sharing or mirroring this repository:
>    ```bash
>    git filter-repo --path config.py --invert-paths
>    git push --force-with-lease origin main
>    ```
>    Then invalidate any forks or caches if previously pushed to a public remote.

## Key Features

- **Human-in-the-loop approval gate**: Default `approval_required` posting mode lets you preview downloaded Reels, inspect warnings (including landscape/non-9:16 notices), edit captions, or reject before anything touches Instagram.
- **Encrypted local credential vault**: OS Keychain master DEK (`com.reelgate.vault` / `master-dek`) protects AES-256-GCM encrypted `vault.bin` (`0600`). AI MCP clients never see credentials, TOTP seeds, session cookies, or local filesystem paths.
- **Strict loopback MCP server**: Stateless Streamable HTTP endpoint bound strictly to `127.0.0.1:<port>/mcp` (default `38471`) with exact `Host` → `Origin` → Bearer token → `MCP-Protocol-Version` middleware checks and instant token rotation.
- **Resilient media & upload pipeline**: Strict HTTPS YouTube URL allowlist, `yt-dlp` downloads (`shell=False`, `--no-playlist`), `ffprobe` inspection, conditional H.264/AAC-LC/`+faststart` transcoding via `ffmpeg`, per-job `0700` temp workspace cleanup, per-account upload locks, cooldowns, daily caps, and circuit breaker.
- **Desktop control plane**: System tray lifecycle (minimize-to-tray keeps MCP running), single-instance lock, live redacted SSE logs, 2FA/checkpoint challenge modal, and SHA-256 verified `yt-dlp` updates.
- **Zero telemetry**: All state, jobs (`jobs.db` WAL), and credentials stay on your machine.

## Quick Start

### Prerequisites

- **Python 3.12** and [`uv`](https://docs.astral.sh/uv/)
- **Node.js 24+** (20+ supported locally) and `npm`
- **Rust** stable toolchain (`rustup`) and Tauri v2 OS prerequisites
- **`ffmpeg` / `ffprobe`** (e.g., `brew install ffmpeg` on macOS)
- **`yt-dlp`** standalone binary (e.g., `brew install yt-dlp` on macOS; updatable in the **Logs & Binaries** tab)

### Install & Launch

```bash
uv sync --project sidecar --python 3.12 --group dev
cd frontend && npm ci && cd ..
npx --prefix frontend tauri dev
```

On first launch, add an Instagram account under **Accounts**, run **Test / Re-login** (completing any TOTP/checkpoint challenge), and copy the generated MCP URL and Bearer token from **Overview & MCP Setup**.

## MCP Tool Reference

Endpoint: `http://127.0.0.1:<PORT>/mcp` (default `38471`). All tools return both `structuredContent` and a JSON text fallback, with recoverable errors emitted as structured MCP tool errors (`isError: true`).

| Tool | Read-Only | Purpose | Key Inputs |
|---|---|---|---|
| `list_accounts` | Yes | List configured accounts with opaque `account_id`, handle, status, posting mode, cooldown, and remaining daily quota. | — |
| `inspect_video` | Yes | Fetch YouTube metadata, Reel compatibility, warnings, and duplicate account IDs without downloading media. | `youtube_url` |
| `submit_reel` | No | Asynchronously enqueue a Reel job and return immediately with `job_id` and initial status. | `account_id`, `youtube_url`, `caption`, `idempotency_key`, `cover_timestamp_sec?`, `force_repost?` |
| `get_job_status` | Yes | Fetch progress, status, Instagram permalink, and sanitized error details for one job. | `job_id` |
| `list_jobs` | Yes | List recent Reel jobs newest first, optionally filtered by account or status. | `account_id?`, `status?`, `limit?` |
| `cancel_job` | No (destructive) | Cancel a job that has not entered `uploading` or a terminal state and remove its temp directory. | `job_id` |

## Client Config Snippets

Replace `<PORT>` (default `38471`) and `<MCP_TOKEN>` with values from the **Overview & MCP Setup** tab. Always use `127.0.0.1` (never `localhost`).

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

## Architecture

- **Rust Desktop Host (`src-tauri/`)** — Owns OS Keychain DEK, AES-256-GCM `vault.bin`, loopback Vault Callback API, single-instance lock, system tray, `yt-dlp` SHA-256 updater, read-only SQLite fallback, and sidecar lifecycle (`stdin` JSON bootstrap + EOF watchdog).
- **React + TypeScript Dashboard (`frontend/`)** — Modular React 18 + Vite 6 interface for server lifecycle, MCP snippets, accounts & challenge resolution, approval queue with preview, jobs history, and live redacted logs.
- **Python 3.12 Sidecar (`sidecar/`)** — Stateless Streamable HTTP MCP server, Internal Control API + SSE event bus, sole SQLite WAL writer (`jobs.db`), media pipeline (`yt-dlp` / `ffprobe` / `ffmpeg`), and session-cached `instagrapi` uploader.

For full module maps, unidirectional layer rules, and agent guardrails, see [AGENTS.md](AGENTS.md). For frozen schemas, endpoints, headers, error codes, and IPC commands, see [docs/CONTRACT.md](docs/CONTRACT.md). Sidecar-specific details live in [sidecar/README.md](sidecar/README.md).

## Development & Testing

```bash
# Python sidecar: format, lint, syntax, and full test suite
uv run --project sidecar --python 3.12 ruff format --check sidecar tests
uv run --project sidecar --python 3.12 ruff check sidecar tests
uv run --project sidecar --python 3.12 python -c "import pathlib, py_compile; [py_compile.compile(str(p), doraise=True) for r in ('sidecar', 'tests') for p in sorted(pathlib.Path(r).rglob('*.py')) if '.venv' not in p.parts]"
uv run --project sidecar --python 3.12 pytest -v tests
bash -n scripts/build_sidecar.sh

# Rust host: format, clippy, and unit tests
cargo fmt --manifest-path src-tauri/Cargo.toml -- --check
cargo clippy --manifest-path src-tauri/Cargo.toml --all-targets -- -D warnings
cargo test --manifest-path src-tauri/Cargo.toml

# Frontend: typecheck and production build
npm --prefix frontend exec tsc -- --noEmit
npm --prefix frontend run build
```

To optionally build a standalone PyInstaller `--onedir` sidecar bundle:

```bash
./scripts/build_sidecar.sh aarch64-apple-darwin
# Intel macOS / Rosetta 2:
# arch -x86_64 ./scripts/build_sidecar.sh x86_64-apple-darwin
```

## Contributing, Security & License

- **Contributing**: See [CONTRIBUTING.md](CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
- **Security**: Report vulnerabilities privately per [SECURITY.md](SECURITY.md).
- **Changelog**: Track releases in [CHANGELOG.md](CHANGELOG.md).
- **License**: [MIT](LICENSE) © 2026 Raj Shaurya.
