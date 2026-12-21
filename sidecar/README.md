# Insta-Agent Python Sidecar

Python 3.12 loopback MCP Streamable HTTP server, Internal Control API, SQLite WAL store, media pipeline (`yt-dlp` / `ffprobe` / `ffmpeg`), and session-cached `instagrapi` uploader.

All routes, schemas, headers, error codes, and bootstrap fields follow [`docs/CONTRACT.md`](../docs/CONTRACT.md).

## SDK Choice

- Pinned **`mcp>=1.9.0`** (resolved to `mcp==2.4.0` in `uv.lock`).
- Uses `mcp.server.lowlevel.Server` + `StreamableHTTPSessionManager(stateless=True, json_response=True)` rather than a higher-level decorator wrapper so that:
  - Every tool exposes the exact contract `inputSchema`, `outputSchema`, and `ToolAnnotations` (`title`, `readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`).
  - Every tool response sets both `structuredContent` and a JSON `text` content fallback.
  - Recoverable errors return structured MCP tool errors (`isError: true`) with exact contract error codes.
  - Outer Starlette middleware enforces exact transport security order (`Host` -> `Origin` -> Bearer -> `MCP-Protocol-Version`).

## Layout

- `db/schema.sql`, `db/store.py` — SQLite WAL store (`BEGIN IMMEDIATE`, `UNIQUE(idempotency_key)`, partial unique index `idx_jobs_active_dedup`, startup crash reconciliation).
- `engine/workspace.py` — Per-job isolated `tmp/job_<ulid>/` (`0700`), strict containment check, orphan sweeper, subprocess group kill (`os.killpg`).
- `engine/media.py` — Strict YouTube URL canonicalization & SSRF defense, `yt-dlp` (`shell=False`, `--no-playlist`), `ffprobe` inspection (landscape/non-9:16 uploaded as-is with warning), conditional `ffmpeg` H.264/AAC-LC/`+faststart` transcode, `cover.jpg` extraction.
- `engine/instagram.py` — `VaultClient` (Rust loopback callback API) and session-cached `InstagramEngine` (`delay_range=[2, 5]`, `clip_upload(thumbnail=cover.jpg)`, 2FA/`pyotp` & challenge handling).
- `security.py` — Constant-time auth comparison, header checks, caption sanitization, log/error redaction + runtime `SecretRegistry`, ULID generator.
- `orchestrator.py` — Per-account upload lock, global media semaphore (`2`), cooldown/daily cap/circuit breaker, human-in-the-loop approval gate, challenge resume, SSE event bus.
- `mcp_server.py` — Stateless Streamable HTTP MCP server (`127.0.0.1:<mcp_port>/mcp`).
- `internal_api.py` — Internal Control API + SSE stream (`127.0.0.1:<internal_port>/internal/*`).
- `main.py` — Single-line `stdin` JSON bootstrap reader, `stdin` EOF watchdog (`os._exit(0)`), dual loopback `uvicorn` runner.

## Commands

Run from the repository root:

```bash
uv sync --project sidecar --python 3.12
uv run --project sidecar --python 3.12 ruff check sidecar/
uv run --project sidecar --python 3.12 pytest -v sidecar/tests/
uv run --project sidecar --python 3.12 python -m sidecar.main
```

(`sidecar.main` expects one single-line JSON bootstrap object on `stdin` and keeps `stdin` open for the process lifetime; closing `stdin` triggers immediate exit.)
