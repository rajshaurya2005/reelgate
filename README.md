# Insta-Agent

Local Tauri v2 desktop app + loopback MCP Streamable HTTP server for approval-gated Instagram Reels publishing from YouTube video URLs.

> **Security Notice — Rotate Exposed Credentials**
> Plaintext Instagram passwords were previously committed in `config.py` at commit `17d2386`. Although `config.py` has been removed from the working tree, it remains in git history until purged:
> 1. **Rotate passwords immediately** for every Instagram account previously listed in `config.py` (at commit `17d2386`) and enable TOTP 2FA.
> 2. *(Optional, manual)* Purge `config.py` from git history before sharing or mirroring this repository:
>    ```bash
>    git filter-repo --path config.py --invert-paths
>    git push --force-with-lease origin main
>    ```
>    Then invalidate any forks/caches if previously pushed to a public remote.

## Architecture

- **Tauri v2 Rust Host (`src-tauri/`)** — Owns OS Keychain master DEK, AES-256-GCM encrypted `vault.bin` (`0600`), loopback Vault Callback API, single-instance lock, system tray, and sidecar lifecycle (`stdin` bootstrap + EOF watchdog).
- **React + TypeScript UI (`frontend/`)** — Dashboard for server status & MCP setup snippets, account management & 2FA/challenge prompts, video approval queue, jobs history, and live redacted logs.
- **Python 3.12 MCP Sidecar (`sidecar/`)** — Stateless Streamable HTTP MCP server (`127.0.0.1:<port>/mcp`), Internal Control API + SSE, sole writer to SQLite `jobs.db` (WAL), `yt-dlp` + `ffmpeg`/`ffprobe` media pipeline, and session-cached `instagrapi` uploader.

All cross-boundary schemas, ports, headers, error codes, and IPC contracts are frozen in [docs/CONTRACT.md](docs/CONTRACT.md).

## Prerequisites

- **Python 3.12** and [`uv`](https://docs.astral.sh/uv/)
- **Node.js 20+** and `npm` (or `pnpm`)
- **Rust** toolchain (`rustup`, stable) and Tauri v2 system prerequisites
- **`ffmpeg` / `ffprobe`** (e.g., `brew install ffmpeg` on macOS)
- **`yt-dlp`** standalone binary (e.g., `brew install yt-dlp` on macOS; managed/updatable via the app in production)

## Development Quickstart

*(Scaffolded in subsequent tickets under `sidecar/`, `frontend/`, and `src-tauri/`.)*

```bash
# Sidecar (Python 3.12 managed by uv)
uv sync --project sidecar

# Desktop app (Tauri v2 + React dev mode)
cd frontend && npm install
cd .. && cargo tauri dev
```

Default runtime settings: `approval_required` posting mode, `127.0.0.1:38471` MCP endpoint, minimize-to-tray enabled, and landscape videos uploaded as-is with a warning.

## MCP Client Setup

Copy the generated URL (`http://127.0.0.1:38471/mcp`) and Bearer token from the app's **Overview & MCP Setup** tab. Always use `127.0.0.1` (not `localhost`).

### Claude Code
```bash
claude mcp add --transport http insta-agent http://127.0.0.1:38471/mcp \
  --header "Authorization: Bearer <MCP_TOKEN>"
```

### Cursor (`.cursor/mcp.json`)
```json
{
  "mcpServers": {
    "insta-agent": {
      "url": "http://127.0.0.1:38471/mcp",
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
      "serverUrl": "http://127.0.0.1:38471/mcp",
      "headers": {
        "Authorization": "Bearer <MCP_TOKEN>"
      }
    }
  }
}
```
