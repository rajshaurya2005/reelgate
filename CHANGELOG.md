# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- **YouTube clip trimming (`RG-001`)**: Added optional `clip_start_sec` and `clip_end_sec` inputs (3–180s) to MCP `submit_reel`, padded `yt-dlp --download-sections` fetching, frame-accurate `ffmpeg` `-ss`/`-t` transcoding with post-trim re-probing, clip-aware SQLite deduplication (`idx_jobs_active_dedup`), idempotent DB migrations (`sidecar/db/migrations.py`), and clip range badges in the Approvals and Jobs views.
- **9:16 aspect-ratio reframing (`RG-002`)**: Added `reframe_mode` (`original` | `center_crop` | `blur_pad`) to MCP `submit_reel`, `1080x1920` `yuv420p` `setsar=1` FFmpeg filtergraphs (`sidecar/engine/media_filters.py`), non-9:16 warning suppression for reframed outputs, Rust/TS `ReframeMode` contract parity, and reframe badges in Approvals.
- **Scheduled publishing (`RG-003`)**: Added `scheduled` job status and optional `scheduled_for` UTC timestamp (up to 30 days ahead) across MCP `submit_reel`, `POST /internal/jobs/{job_id}/approve`, Tauri `approve_job`, and SQLite (with transactional table-rebuild migration for legacy DBs). Added local `JobScheduler` (`sidecar/core/scheduler.py`) respecting per-account dispatch serialization, cooldowns, daily caps, and auth state, plus `datetime-local` scheduling controls in Approvals and scheduled timestamp display in Jobs.
- **Native desktop notifications for tray mode (`RG-004`)**: Added `tauri-plugin-notification` with focus-gated, redacted OS notifications in `src-tauri/src/sidecar/notify.rs` for `approval:created` and `account:challenge_required` SSE events when the main window is hidden or unfocused.
- **Interactive cover frame picker (`RG-005`)**: Added `POST /internal/jobs/{job_id}/cover`, Tauri `update_job_cover`, atomic per-job locked cover extraction (`sidecar/core/approvals.py`), and `ApprovalCard.tsx` with video-scrubber "Use Current Frame as Cover" controls, timestamp readout, and cache-busted thumbnail previews.

### Fixed
- **Scheduled workspace preservation**: Fixed `WorkspaceManager.sweep_orphans()` so active/scheduled job directories are never deleted by `max_age_sec` on restart.
- **CI tool config resolution**: Passed `--config sidecar/pyproject.toml` to `ruff` and `-c sidecar/pyproject.toml` to `pytest` in `.github/workflows/ci.yml` and `AGENTS.md` so root-level runs apply sidecar lint/format/pytest configuration consistently across `sidecar/` and `tests/`.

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
