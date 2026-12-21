# reelgate Python Sidecar

Python 3.12 loopback MCP Streamable HTTP server, Internal Control API, SQLite WAL store, media pipeline (`yt-dlp` / `ffprobe` / `ffmpeg`), and session-cached `instagrapi` uploader.

All routes, schemas, headers, error codes, and bootstrap fields follow [`docs/CONTRACT.md`](../docs/CONTRACT.md). Architectural rules and layer boundaries are documented in [`AGENTS.md`](../AGENTS.md).

## SDK Choice

- Pinned **`mcp>=1.9.0`** (resolved to `mcp==2.4.0` in `uv.lock`).
- Uses `mcp.server.lowlevel.Server` + `StreamableHTTPSessionManager(stateless=True, json_response=True)` rather than a higher-level decorator wrapper so that:
  - Every tool exposes the exact contract `inputSchema`, `outputSchema`, and `ToolAnnotations` (`title`, `readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`).
  - Every tool response sets both `structuredContent` and a JSON `text` content fallback.
  - Recoverable errors return structured MCP tool errors (`isError: true`) with exact contract error codes.
  - Outer Starlette middleware enforces exact transport security order (`Host` → `Origin` → Bearer → `MCP-Protocol-Version`).

## Layout

- **Entrypoints**: `main.py` (single-line `stdin` JSON bootstrap reader, EOF watchdog via `os._exit(0)`, dual loopback `uvicorn` runner), `__init__.py`.
- **Interfaces**:
  - `mcp_server.py` (facade) + `interfaces/mcp_schemas.py`, `interfaces/mcp_tool_defs_read.py`, `interfaces/mcp_tool_defs_write.py`, `interfaces/mcp_tools.py`, `interfaces/mcp_middleware.py` — stateless Streamable HTTP MCP server (`127.0.0.1:<mcp_port>/mcp`).
  - `internal_api.py` (facade) + `interfaces/internal_common.py`, `interfaces/internal_routes_system.py`, `interfaces/internal_routes_accounts.py`, `interfaces/internal_routes_jobs.py` — Internal Control API + SSE stream (`127.0.0.1:<internal_port>/internal/*`).
- **Core**: `orchestrator.py` (facade) + `core/config.py`, `core/events.py`, `core/challenges.py`, `core/submission.py`, `core/media_pipeline.py`, `core/upload_pipeline.py`, `core/lifecycle.py` — per-account upload locks, global media semaphore (`2`), rate limits, circuit breaker, approval gate, challenge resume, and SSE event bus.
- **Database (`db/`)**: `schema.sql`, `models.py`, `connection.py`, `accounts.py`, `rate_limits.py`, `jobs_queries.py`, `jobs_reconcile.py`, `jobs_mutations.py`, `store.py` (facade) — sole writer of SQLite WAL `jobs.db` (`BEGIN IMMEDIATE`, `UNIQUE(idempotency_key)`, partial unique index `idx_jobs_active_dedup`, startup crash reconciliation).
- **Engine (`engine/`)**:
  - Media: `url_validation.py`, `media_models.py`, `subprocess_runner.py`, `workspace.py`, `ytdlp_runner.py`, `media_transcode.py`, `media.py` (facade).
  - Instagram: `ig_models.py`, `ig_vault.py`, `ig_client.py`, `instagram.py` (facade).
- **Foundation**: `security.py` — constant-time auth comparison, header validation, caption sanitization, ULID generation, log/error redaction, and runtime `SecretRegistry`.
- **Tests** (at repo root): `tests/unit/` (`test_security.py`, `test_media.py`, `test_store.py`, `test_orchestrator.py`), `tests/integration/` (`test_mcp_server.py`, `test_internal_api.py`, `test_sidecar_lifecycle.py`, `test_contract_parity.py`), plus `tests/test_no_comments.py` and `tests/test_repo_hygiene.py`.

## Commands

Run from the repository root:

```bash
uv sync --project sidecar --python 3.12 --group dev
uv run --project sidecar --python 3.12 ruff format --check sidecar tests
uv run --project sidecar --python 3.12 ruff check sidecar tests
uv run --project sidecar --python 3.12 python -c "import pathlib, py_compile; [py_compile.compile(str(p), doraise=True) for r in ('sidecar', 'tests') for p in sorted(pathlib.Path(r).rglob('*.py')) if '.venv' not in p.parts]"
uv run --project sidecar --python 3.12 pytest -v tests
uv run --project sidecar --python 3.12 python -m sidecar.main
```

(`sidecar.main` expects one single-line JSON bootstrap object on `stdin` and keeps `stdin` open for the process lifetime; closing `stdin` triggers immediate exit. All logging goes strictly to `stderr`.)
