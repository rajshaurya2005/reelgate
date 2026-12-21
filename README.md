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

- **Tauri v2 Rust Host (`src-tauri/`)** — Owns OS Keychain master DEK (`com.insta-agent.vault` / `master-dek`), AES-256-GCM encrypted `vault.bin` (`0600`), loopback Vault Callback API (`127.0.0.1:0`), single-instance lock, system tray, `yt-dlp` SHA-256 updater, and sidecar lifecycle (`stdin` bootstrap + EOF watchdog).
- **React + TypeScript UI (`frontend/`)** — Dashboard for server status & MCP setup snippets, account management & 2FA/challenge prompts, video approval queue, jobs history, and live redacted logs.
- **Python 3.12 MCP Sidecar (`sidecar/`)** — Stateless Streamable HTTP MCP server (`127.0.0.1:<port>/mcp`), Internal Control API + SSE, sole writer to SQLite `jobs.db` (WAL), `yt-dlp` + `ffmpeg`/`ffprobe` media pipeline, and session-cached `instagrapi` uploader.

All cross-boundary schemas, ports, headers, error codes, and IPC contracts are frozen in [docs/CONTRACT.md](docs/CONTRACT.md).

## Repository Layout

```text
insta-agent/
├── docs/
│   └── CONTRACT.md                 # Frozen cross-boundary contract
├── frontend/
│   ├── index.html
│   ├── package.json
│   ├── package-lock.json
│   ├── tsconfig.json
│   ├── vite.config.ts
│   └── src/
│       ├── App.tsx
│       ├── main.tsx
│       ├── styles.css
│       ├── types.ts
│       ├── lib/ipc.ts
│       └── pages/
│           ├── Accounts.tsx
│           ├── Approvals.tsx
│           ├── Jobs.tsx
│           ├── Logs.tsx
│           └── Overview.tsx
├── scripts/
│   └── build_sidecar.sh            # Optional PyInstaller --onedir bundler
├── sidecar/
│   ├── __init__.py
│   ├── main.py
│   ├── mcp_server.py
│   ├── internal_api.py
│   ├── orchestrator.py
│   ├── security.py
│   ├── pyproject.toml
│   ├── uv.lock
│   ├── README.md
│   ├── db/
│   │   ├── schema.sql
│   │   └── store.py
│   ├── engine/
│   │   ├── instagram.py
│   │   ├── media.py
│   │   └── workspace.py
│   └── tests/
│       ├── test_mcp_and_internal.py
│       ├── test_media.py
│       ├── test_security.py
│       └── test_store_orchestrator.py
├── src-tauri/
│   ├── Cargo.toml
│   ├── Cargo.lock
│   ├── build.rs
│   ├── tauri.conf.json
│   ├── capabilities/default.json
│   ├── icons/
│   └── src/
│       ├── main.rs
│       ├── lib.rs
│       ├── db.rs
│       ├── ipc.rs
│       ├── models.rs
│       ├── redact.rs
│       ├── sidecar.rs
│       ├── updater.rs
│       └── vault.rs
└── tests/
    └── e2e/
        └── test_sidecar_integration.py
```

## Prerequisites

- **Python 3.12** and [`uv`](https://docs.astral.sh/uv/)
- **Node.js 20+** and `npm`
- **Rust** toolchain (`rustup`, stable) and Tauri v2 system prerequisites
- **`ffmpeg` / `ffprobe`** (e.g., `brew install ffmpeg` on macOS)
- **`yt-dlp`** standalone binary (e.g., `brew install yt-dlp` on macOS; managed/updatable via the app's **Logs & Binaries** tab)

## Development & Verification Commands

```bash
# Sidecar setup, lint, unit tests, and E2E integration suite
uv sync --project sidecar --python 3.12
uv run --project sidecar --python 3.12 ruff check sidecar/ tests/e2e/
uv run --project sidecar --python 3.12 pytest -v sidecar/tests/ tests/e2e/

# Rust host check & tests
cargo check --manifest-path src-tauri/Cargo.toml
cargo test --manifest-path src-tauri/Cargo.toml

# Frontend install, typecheck, and build
cd frontend && npm ci && npm exec tsc -- --noEmit && npm run build

# Run desktop app in dev mode (from repo root)
npx --prefix frontend tauri dev
```

Default runtime settings: `approval_required` posting mode, `127.0.0.1:38471` MCP endpoint, minimize-to-tray enabled, and landscape videos uploaded as-is with a warning.

## Optional Standalone Sidecar Packaging

Development stays `uv`-managed (`uv run --project sidecar --python 3.12 python -m sidecar.main`). To optionally bundle the sidecar as a PyInstaller `--onedir` artifact:

```bash
bash -n scripts/build_sidecar.sh
./scripts/build_sidecar.sh aarch64-apple-darwin
# On Intel macOS / Rosetta 2:
# arch -x86_64 ./scripts/build_sidecar.sh x86_64-apple-darwin
```

`src-tauri/tauri.conf.json` intentionally omits sidecar bundling by default. When shipping a standalone build, add the resource hook under `bundle` so `src-tauri/src/sidecar.rs` resolves `<resource_dir>/sidecar/insta-agent-sidecar`:

```json
"resources": {
  "../dist/sidecar/aarch64-apple-darwin/insta-agent-sidecar": "sidecar"
}
```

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

## Manual Live-Test Checklist

- [ ] **Real `yt-dlp` binary**: Install standalone `yt-dlp` (or run **Logs & Binaries → Update yt-dlp**), verify `ytdlp_version` populates in `/internal/health` and the UI.
- [ ] **Sandbox Instagram account**: Add a dedicated test/sandbox IG account via **Accounts → Add Account**, run **Test / Re-login**, verify OS Keychain DEK + `vault.bin` (`0600`) creation and optional TOTP/challenge modal flow.
- [ ] **Approval gate & media preview**: Submit a short vertical YouTube video and a landscape YouTube video via MCP; verify video preview plays in **Approvals**, landscape warning banner appears, caption edit works, and reject cleans up `tmp/job_*`.
- [ ] **Live upload**: Approve one sandbox Reel; verify `ig_media_id` / `ig_permalink`, cooldown enforcement, and daily cap decrement.
- [ ] **Claude Code**: Register snippet from **Overview & MCP Setup**, verify `list_accounts`, `inspect_video`, `submit_reel`, `get_job_status`, `list_jobs`, `cancel_job`.
- [ ] **Cursor**: Paste `.cursor/mcp.json` snippet, verify tools load with annotations and `outputSchema`.
- [ ] **agy CLI**: Paste `mcp_config.json` snippet (`serverUrl`), verify tool discovery and token rotation immediately yields `401` on old token.
- [ ] **Tray & restart behavior**: Close window (stays running in tray), quit via **Quit Insta-Agent** (sidecar exits cleanly), and reopen while verifying `jobs.db` read-only fallback when stopped.
