# Contributing to reelgate

Thank you for contributing to reelgate. Read [AGENTS.md](AGENTS.md) before making architectural or cross-boundary changes.

## Prerequisites & Setup

- **Python 3.12** + [`uv`](https://docs.astral.sh/uv/)
- **Node.js 24+** (20+ locally) + `npm`
- **Rust** stable toolchain (`rustup`) with `rustfmt`, `clippy`, and Tauri v2 OS dependencies
- **`ffmpeg`**, **`ffprobe`**, and **`yt-dlp`** (needed only for manual end-to-end runs; automated tests are offline)

```bash
git clone https://github.com/rajshaurya2005/reelgate.git
cd reelgate
uv sync --project sidecar --python 3.12 --group dev
npm --prefix frontend ci
npx --prefix frontend tauri dev
```

## Standards

All coding rules, unidirectional layer boundaries, and CI verification commands live in [AGENTS.md](AGENTS.md) and [.github/workflows/ci.yml](.github/workflows/ci.yml). Key requirements:

- **Enforced hygiene**: Source/test files `<= 300` lines, zero code comments or inline suppressions, no circular imports, no inline `on*=` HTML handlers.
- **Cross-boundary changes**: Coordinate changes to routes, MCP tools, schemas, error codes, or IPC commands across `sidecar/`, `src-tauri/`, and `frontend/` (verified by `tests/integration/test_contract_parity.py`).
- **Security**: Bind local listeners strictly to `127.0.0.1`, log sidecar output only to `stderr`, redact secrets/paths, and never commit tokens, `vault.bin`, `.db` files, or media.

## Pull Request Process

1. Branch from `main` and keep PRs focused on one cohesive change.
2. Add or update tests under `tests/` or `src-tauri/src/**/tests.rs`.
3. Run the verification commands in [AGENTS.md](AGENTS.md) and complete `.github/PULL_REQUEST_TEMPLATE.md`.
4. Discuss new runtime dependencies or runtime version changes in an issue first.

By participating, you agree to abide by the [Code of Conduct](CODE_OF_CONDUCT.md).
