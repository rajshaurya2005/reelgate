## Summary

Describe the change and why it is needed.

## Related Issues

Closes #

## Checklist

- [ ] CI checks pass locally (Python `ruff`/`pytest`, Rust `fmt`/`clippy`/`test`, Frontend `tsc`/`build`, `bash -n scripts/build_sidecar.sh`).
- [ ] Source and test files remain `<= 300` lines with zero comments or inline suppressions.
- [ ] Unidirectional layer boundaries respected; sidecar logs go only to `stderr`.
- [ ] Any cross-boundary contract changes (routes, MCP tools, schemas, error codes, IPC) are coordinated across `sidecar/`, `src-tauri/`, and `frontend/`.
- [ ] No secrets, tokens, `vault.bin`, `.db` files, or local paths committed or leaked.
- [ ] No unapproved dependencies or runtime version changes.
