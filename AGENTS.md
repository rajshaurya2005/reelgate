# AGENTS.md

Operational guide for contributors and automated coding agents working in **reelgate**. Cross-boundary contracts (schemas, ports, headers, error codes, IPC names) are frozen in [docs/CONTRACT.md](docs/CONTRACT.md).

## Commands

Run from the repository root. These commands match [.github/workflows/ci.yml](.github/workflows/ci.yml).

### Install
```bash
uv sync --project sidecar --python 3.12 --group dev
cd frontend && npm ci
```

### Dev Run
```bash
npx --prefix frontend tauri dev
uv run --project sidecar --python 3.12 python -m sidecar.main
```
(`sidecar.main` expects one single-line JSON bootstrap object on `stdin` and exits immediately on `stdin` EOF.)

### Format Check & Lint
```bash
uv run --project sidecar --python 3.12 ruff format --check sidecar tests
uv run --project sidecar --python 3.12 ruff check sidecar tests
cargo fmt --manifest-path src-tauri/Cargo.toml -- --check
cargo clippy --manifest-path src-tauri/Cargo.toml --all-targets -- -D warnings
bash -n scripts/build_sidecar.sh
```

### Syntax, Type & Compile Check
```bash
uv run --project sidecar --python 3.12 python -c "import pathlib, py_compile; [py_compile.compile(str(p), doraise=True) for r in ('sidecar', 'tests') for p in sorted(pathlib.Path(r).rglob('*.py')) if '.venv' not in p.parts]"
npm --prefix frontend exec tsc -- --noEmit
npm --prefix frontend run build
```

### Full Test Suite
```bash
uv run --project sidecar --python 3.12 pytest -v tests
cargo test --manifest-path src-tauri/Cargo.toml
```

## Architecture Map

| Path | Responsibility |
|---|---|
| `sidecar/__init__.py` | Python sidecar package marker and metadata. |
| `sidecar/main.py` | Single-line `stdin` JSON bootstrap reader, EOF watchdog (`os._exit(0)`), dual loopback `uvicorn` runner. |
| `sidecar/security.py` | Constant-time auth comparison, header validation, caption sanitization, ULID generation, log redaction, `SecretRegistry`. |
| `sidecar/db/` | SQLite WAL store (`schema.sql`, `models.py`, `connection.py`, `accounts.py`, `rate_limits.py`, `jobs_queries.py`, `jobs_reconcile.py`, `jobs_mutations.py`, `store.py` facade). Sole writer of `jobs.db`. |
| `sidecar/engine/` | Media & Instagram engines (`url_validation.py`, `media_models.py`, `subprocess_runner.py`, `workspace.py`, `ytdlp_runner.py`, `media_transcode.py`, `media.py` facade, `ig_models.py`, `ig_vault.py`, `ig_client.py`, `instagram.py` facade). |
| `sidecar/core/` | Orchestration internals (`config.py`, `events.py`, `challenges.py`, `submission.py`, `media_pipeline.py`, `upload_pipeline.py`, `lifecycle.py`). |
| `sidecar/orchestrator.py` | Orchestrator facade coordinating locks, media semaphore, rate limits, approval gate, challenge resume, and SSE bus. |
| `sidecar/interfaces/` | Protocol & route handlers (`mcp_schemas.py`, `mcp_tool_defs_read.py`, `mcp_tool_defs_write.py`, `mcp_tools.py`, `mcp_middleware.py`, `internal_common.py`, `internal_routes_system.py`, `internal_routes_accounts.py`, `internal_routes_jobs.py`). |
| `sidecar/mcp_server.py` | Stateless Streamable HTTP MCP server facade (`127.0.0.1:<mcp_port>/mcp`). |
| `sidecar/internal_api.py` | Internal Control API + SSE stream facade (`127.0.0.1:<internal_port>/internal/*`). |
| `src-tauri/build.rs` | Tauri v2 build script. |
| `src-tauri/src/main.rs` | Desktop binary entrypoint calling `reelgate_lib::run()`. |
| `src-tauri/src/lib.rs` | Tauri app builder, single-instance lock, system tray, window close-to-tray, IPC handler registration. |
| `src-tauri/src/models.rs` | Shared Rust DTOs for accounts, jobs, server status, and vault payloads. |
| `src-tauri/src/redact.rs` | Rust log and diagnostic export redaction utilities. |
| `src-tauri/src/db/` | Read-only SQLite fallback (`mod.rs`, `queries.rs`, `tests.rs`) using URI `?mode=ro` when sidecar is stopped. |
| `src-tauri/src/vault/` | OS Keychain DEK + AES-256-GCM `vault.bin` and loopback Vault Callback API (`mod.rs`, `crypto.rs`, `store.rs`, `server.rs`, `tests.rs`). |
| `src-tauri/src/sidecar/` | Sidecar supervisor (`mod.rs`, `lifecycle.rs`, `process.rs`, `http.rs`, `sse.rs`, `snippets.rs`, `tests.rs`). |
| `src-tauri/src/updater.rs` | Standalone `yt-dlp` release check, SHA-256 verified update, and hot-swap trigger. |
| `src-tauri/src/ipc/` | Tauri IPC command handlers (`mod.rs`, `server.rs`, `accounts.rs`, `jobs.rs`, `maintenance.rs`). |
| `frontend/index.html` | Vite HTML shell (declarative markup only, no inline handlers). |
| `frontend/vite.config.ts` | Vite 6 + React configuration. |
| `frontend/src/main.tsx` | React 18 root mount. |
| `frontend/src/App.tsx` | Top-level layout, navigation state, and Tauri event subscriptions. |
| `frontend/src/types.ts` | TypeScript interfaces mirroring `docs/CONTRACT.md`. |
| `frontend/src/lib/` | IPC & UI primitives (`ipc.ts`, `format.ts`, `preview.ts`). |
| `frontend/src/components/` | Reusable UI (`Sidebar.tsx`, `accounts/{AccountAddModal,AccountCard,AccountEditModal,ChallengeModal}.tsx`, `overview/{PortAuthCard,RotateTokenModal,ServerLifecycleCard,SnippetCard}.tsx`). |
| `frontend/src/pages/` | Dashboard views (`Overview.tsx`, `Accounts.tsx`, `Approvals.tsx`, `Jobs.tsx`, `Logs.tsx`). |
| `frontend/src/styles/` | Modular stylesheets (`tokens.css`, `layout.css`, `components.css`, `forms.css`, `pages.css`, `modals.css`) imported by `frontend/src/styles.css`. |
| `tests/conftest.py` | Shared pytest fixtures and mock helpers. |
| `tests/comment_scanner.py` | AST/token scanner enforcing the zero-comment policy. |
| `tests/test_no_comments.py` | Automated check verifying zero comments across source files. |
| `tests/test_repo_hygiene.py` | Checks file-size caps (`<= 300` lines), layout, and repo hygiene invariants. |
| `tests/unit/` | Unit tests (`test_security.py`, `test_media.py`, `test_store.py`, `test_orchestrator.py`). |
| `tests/integration/` | Integration tests (`test_mcp_server.py`, `test_internal_api.py`, `test_sidecar_lifecycle.py`, `test_contract_parity.py`). |
| `scripts/build_sidecar.sh` | Optional PyInstaller `--onedir` sidecar bundler. |
| `docs/CONTRACT.md` | Frozen cross-boundary API, schema, header, error code, and IPC contract. |

## Layer Boundaries (Unidirectional — Zero Circular Imports)

Dependencies flow strictly downward. Lower layers must never import higher layers.

- **Python Sidecar (`sidecar/`)**:
  `entrypoints` (`main.py`, `__init__.py`) → `interfaces` (`mcp_server.py`, `internal_api.py`, `interfaces/*`) → `core` (`orchestrator.py`, `core/*`) → `engine` & `db` (`engine/*`, `db/*`) → `foundation` (`security.py`, `engine/url_validation.py`, `engine/media_models.py`, `engine/subprocess_runner.py`, `engine/workspace.py`, `engine/ig_models.py`, `core/config.py`)
- **Rust Host (`src-tauri/src/`)**:
  `entrypoints` (`main.rs`, `lib.rs`) → `interfaces` (`ipc/*`) → `core` (`sidecar/*`, `vault/*`, `db/*`, `updater.rs`) → `foundation` (`models.rs`, `redact.rs`)
- **Frontend UI (`frontend/src/`)**:
  `entrypoints` (`main.tsx`, `App.tsx`) → `pages/*` → `components/*` → `lib/*` → `types.ts`

## Guardrails

### Always
- Keep every source file `<= 300` lines; split cleanly by responsibility when approaching the limit.
- Define explicit JSON schemas, types, and concise factual descriptions matching [docs/CONTRACT.md](docs/CONTRACT.md).
- Route all Python sidecar logging strictly to `stderr` (never `stdout`).
- Bind all local listeners strictly to `127.0.0.1` and run full redaction on logs and error messages.
- Run the full verification suite above before opening or updating a PR.

### Ask First
- Changing public APIs, routes, error codes, response shapes, or SQLite/vault schemas.
- Changing CLI flags, bootstrap JSON fields, or environment behavior.
- Changing MCP tool names, arguments, annotations, or server instructions.
- Adding, removing, or upgrading runtime dependencies.
- Changing supported Python, Rust, or Node.js runtime versions.

### Never
- Add code comments or inline lint/type suppressions (enforced by `tests/test_no_comments.py`).
- Pollute `stdout` in MCP or protocol modules.
- Introduce circular imports or cross-layer upward imports.
- Use inline `on*=` event handlers in HTML.
- Introduce unapproved bundlers, state frameworks, or CSS frameworks.
- Expose credentials, TOTP seeds, session JSON, `internal_secret`, or local filesystem paths in MCP responses or logs.
