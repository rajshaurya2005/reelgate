# Contributing to reelgate

Thank you for contributing to reelgate. Please read [AGENTS.md](AGENTS.md) and [docs/CONTRACT.md](docs/CONTRACT.md) before making architectural or cross-boundary changes.

## Prerequisites

- **Python 3.12** and [`uv`](https://docs.astral.sh/uv/)
- **Node.js 24+** (20+ compatible locally) and `npm`
- **Rust** stable toolchain (`rustup`) with `rustfmt` and `clippy`, plus Tauri v2 OS dependencies
- **`ffmpeg`**, **`ffprobe`**, and standalone **`yt-dlp`** (required only for manual end-to-end media runs; automated tests are offline)

## Local Development Setup

```bash
git clone https://github.com/rajshaurya2005/reelgate.git
cd reelgate

uv sync --project sidecar --python 3.12 --group dev
npm --prefix frontend ci
npx --prefix frontend tauri dev
```

## Coding Standards

- **File size limit (`<= 300` lines)**: Keep every source file concise and single-responsibility. Split modules cleanly before exceeding 300 lines (enforced by `tests/test_repo_hygiene.py`).
- **Zero-comment policy**: Do not add code comments or inline lint/type suppressions in source files. Express intent through clear naming, types, and module structure (enforced by `tests/test_no_comments.py`).
- **Unidirectional layer boundaries**: Zero circular imports and no upward imports across layers:
  - Python: `entrypoints` → `interfaces` → `core` → `engine` / `db` → `foundation`
  - Rust: `entrypoints` → `interfaces` → `core` → `foundation`
  - Frontend: `entrypoints` → `pages` → `components` → `lib` → `types.ts`
- **Stderr-only logging in sidecar**: Never write logs or diagnostics to `stdout` in the Python sidecar or MCP protocol modules.
- **Declarative HTML**: No inline `on*=` event handlers in HTML templates.
- **Contract-first changes**: Any breaking change to routes, schemas, headers, error codes, ports, or IPC commands must update [docs/CONTRACT.md](docs/CONTRACT.md) and be coordinated across both `sidecar/` and `src-tauri/`/`frontend/`.
- **Security hygiene**: Never commit secrets, tokens, `vault.bin`, `.db` files, or local media artifacts. Always bind local listeners strictly to `127.0.0.1` and redact sensitive values from logs and errors.

## Pre-PR Verification

Run the exact CI checks locally before opening a pull request:

```bash
# Python sidecar
uv run --project sidecar --python 3.12 ruff format --check sidecar tests
uv run --project sidecar --python 3.12 ruff check sidecar tests
uv run --project sidecar --python 3.12 python -c "import pathlib, py_compile; [py_compile.compile(str(p), doraise=True) for r in ('sidecar', 'tests') for p in sorted(pathlib.Path(r).rglob('*.py')) if '.venv' not in p.parts]"
uv run --project sidecar --python 3.12 pytest -v tests
bash -n scripts/build_sidecar.sh

# Rust host
cargo fmt --manifest-path src-tauri/Cargo.toml -- --check
cargo clippy --manifest-path src-tauri/Cargo.toml --all-targets -- -D warnings
cargo test --manifest-path src-tauri/Cargo.toml

# Frontend
npm --prefix frontend exec tsc -- --noEmit
npm --prefix frontend run build
```

## Pull Request Process

1. Fork the repository or create a feature branch from `main`.
2. Keep PRs focused on a single cohesive change with no unrelated reformatting.
3. Add or update unit/integration tests under `tests/` or `src-tauri/src/**/tests.rs`.
4. Confirm all verification commands pass and fill out `.github/PULL_REQUEST_TEMPLATE.md`.
5. Wait for CI checks and maintainer review. Do not introduce new runtime dependencies or change supported runtime versions without prior discussion in an issue.

By participating in this project, you agree to abide by the [Code of Conduct](CODE_OF_CONDUCT.md).
