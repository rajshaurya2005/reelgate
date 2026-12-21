# AGENTS.md

**reelgate** is a local Tauri v2 desktop app and loopback MCP Streamable HTTP server for approval-gated Instagram Reels publishing from YouTube URLs.

## Architecture

- `sidecar/` — Python 3.12 process bootstrapped via a single-line JSON object on `stdin` (exits on `stdin` EOF). Runs the loopback MCP server (`/mcp`), internal control/SSE API (`/internal/*`), job orchestrator & background scheduler, media (`yt-dlp`/`ffmpeg`) & Instagram engines, and is the sole writer of `jobs.db` (SQLite WAL).
- `src-tauri/` — Rust Tauri v2 host. Supervises the sidecar, owns the OS Keychain + AES-256-GCM credential vault (`vault.bin`) and its loopback callback API, provides read-only `jobs.db` fallback when the sidecar is stopped, dispatches focus-gated native desktop notifications, handles `yt-dlp` updates, tray/single-instance lifecycle, and Tauri IPC.
- `frontend/` — Vite + React 18 + TypeScript dashboard communicating with `src-tauri/` via Tauri IPC and events.
- `tests/` — Pytest unit, integration, contract-parity, zero-comment, and repo-hygiene suites.

Dependencies flow strictly downward with zero circular imports:
- `sidecar/`: entrypoints → interfaces → core → engine & db → foundation
- `src-tauri/src/`: entrypoints → `ipc` → services (`sidecar`, `vault`, `db`, `updater`) → `models` / `redact`
- `frontend/src/`: entrypoints → `pages` → `components` → `lib` → `types`

## Commands

Run from repo root (mirrors [.github/workflows/ci.yml](.github/workflows/ci.yml)):

```bash
# Install
uv sync --project sidecar --python 3.12 --group dev
cd frontend && npm ci

# Dev
npx --prefix frontend tauri dev

# Lint, format & typecheck
uv run --project sidecar --python 3.12 ruff format --config sidecar/pyproject.toml --check sidecar tests
uv run --project sidecar --python 3.12 ruff check --config sidecar/pyproject.toml sidecar tests
cargo fmt --manifest-path src-tauri/Cargo.toml -- --check
cargo clippy --manifest-path src-tauri/Cargo.toml --all-targets -- -D warnings
npm --prefix frontend exec tsc -- --noEmit && npm --prefix frontend run build
bash -n scripts/build_sidecar.sh

# Tests
uv run --project sidecar --python 3.12 pytest -c sidecar/pyproject.toml -v tests
cargo test --manifest-path src-tauri/Cargo.toml
```

## Guardrails

- **Zero comments**: Never add code comments or inline lint/type suppressions (enforced by `tests/test_no_comments.py`).
- **300-line cap**: Keep every source and test file `<= 300` lines (enforced by `tests/test_repo_hygiene.py`).
- **Loopback & secrets**: Bind all local listeners strictly to `127.0.0.1`. Route all Python sidecar logging to `stderr` (never pollute `stdout`). Redact credentials, TOTP seeds, session JSON, `internal_secret`, and local paths from logs and MCP responses.
- **UI hygiene**: No inline `on*=` HTML handlers; no unapproved bundlers, state frameworks, or CSS frameworks.
- **Ask first**: Before changing cross-boundary contracts (routes, MCP tools, error codes, bootstrap JSON, SQLite/vault schemas, Tauri IPC), runtime versions, or dependencies.
