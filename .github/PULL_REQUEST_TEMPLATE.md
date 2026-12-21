## Summary

Describe the change and why it is needed.

## Related Issues

Closes #

## Verification Checklist

### Automated Checks (matches CI)
- [ ] `uv run --project sidecar --python 3.12 ruff format --check sidecar tests`
- [ ] `uv run --project sidecar --python 3.12 ruff check sidecar tests`
- [ ] Python `py_compile` syntax check passes for `sidecar/` and `tests/`
- [ ] `uv run --project sidecar --python 3.12 pytest -v tests`
- [ ] `bash -n scripts/build_sidecar.sh`
- [ ] `cargo fmt --manifest-path src-tauri/Cargo.toml -- --check`
- [ ] `cargo clippy --manifest-path src-tauri/Cargo.toml --all-targets -- -D warnings`
- [ ] `cargo test --manifest-path src-tauri/Cargo.toml`
- [ ] `npm --prefix frontend exec tsc -- --noEmit`
- [ ] `npm --prefix frontend run build`

### Architecture & Hygiene
- [ ] Every modified/added source file is `<= 300` lines.
- [ ] Zero code comments or inline lint/type suppressions added.
- [ ] Unidirectional layer boundaries respected (no circular or upward imports).
- [ ] Sidecar logs strictly to `stderr` (never `stdout`).
- [ ] No new unapproved dependencies or runtime version changes.
- [ ] If any cross-boundary schema, route, header, error code, or IPC command changed, `docs/CONTRACT.md` is updated accordingly.
- [ ] No secrets, tokens, `vault.bin`, `.db` files, or local paths committed or leaked to MCP responses/logs.
