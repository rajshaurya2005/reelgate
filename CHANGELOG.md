# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-21

### Added
- **Tauri v2 Rust desktop host (`src-tauri/`)**: OS Keychain master DEK (`com.reelgate.vault` / `master-dek`), AES-256-GCM encrypted `vault.bin`, loopback Vault Callback API, single-instance lock, minimize-to-tray lifecycle, SHA-256 verified `yt-dlp` updater, read-only SQLite fallback (`?mode=ro`), redacted diagnostic exports, and sidecar supervisor with `stdin` JSON bootstrap and EOF watchdog.
- **Python 3.12 MCP sidecar (`sidecar/`)**: Stateless Streamable HTTP MCP server (`127.0.0.1:<port>/mcp`, 6 contract tools with `outputSchema` and annotations), ordered transport security middleware, Internal Control API with SSE event stream, sole-writer SQLite WAL store (`jobs.db`), strict YouTube URL canonicalization, `yt-dlp`/`ffprobe`/`ffmpeg` media pipeline with isolated `0700` workspaces, and session-cached `instagrapi` uploader with cooldowns, daily caps, circuit breaker, and 2FA/checkpoint challenge handling.
- **React 18 + TypeScript dashboard (`frontend/`)**: Views for Overview & MCP Setup (Claude Code, Cursor, and agy CLI snippets plus instant token rotation), Accounts (add/edit/test login/challenge modal), Approvals (video preview, warnings, caption editing), Jobs history, and live redacted Logs.
- **Frozen cross-boundary contract**: `docs/CONTRACT.md` specifying runtime defaults, bootstrap payload, Internal/Vault/MCP APIs, SQLite schema, and Tauri IPC commands.
- **Modular zero-comment architecture**: Reorganized Python sidecar, Rust host, React frontend, and CSS into unidirectional layers with every source file `<= 300` lines and automated enforcement tests (`tests/comment_scanner.py`, `tests/test_no_comments.py`, `tests/test_repo_hygiene.py`).
- **Unified test suite (`tests/`)**: Offline unit tests (`tests/unit/`) and integration/contract-parity tests (`tests/integration/`).
- **OSS governance & CI**: Added `AGENTS.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, `CHANGELOG.md`, MIT `LICENSE`, GitHub issue/PR templates, and `.github/workflows/ci.yml` covering Python 3.12, Rust (`macos-latest`), and Frontend (Node 24).
- **Optional sidecar bundler**: `scripts/build_sidecar.sh` for PyInstaller `--onedir` artifacts.
