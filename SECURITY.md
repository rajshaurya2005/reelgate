# Security Policy

## Supported Versions

| Version | Supported |
|---|---|
| `0.1.x` | Yes |
| `< 0.1.0` | No |

## Reporting a Vulnerability

Do **not** open public GitHub issues for security vulnerabilities. Report privately via [GitHub Security Advisories](https://github.com/rajshaurya2005/reelgate/security/advisories/new) with:

- Affected component (`sidecar/`, `src-tauri/`, `frontend/`, or packaging)
- Steps to reproduce or minimal proof of concept
- Expected impact and any suggested remediation

## Security Model

- **Loopback-only transport**: All local APIs bind strictly to `127.0.0.1`. `/mcp` enforces `Host` → `Origin` rejection (`403`) → constant-time Bearer token (`401`) → `MCP-Protocol-Version` (`400`).
- **Local encrypted vault**: The Rust host owns `vault.bin` (`0600`, AES-256-GCM with per-write 96-bit nonce and atomic swap) keyed by an OS Keychain DEK (`com.reelgate.vault` / `master-dek`).
- **Secret & path isolation**: Sidecar bootstrap secrets pass over a single-line `stdin` JSON payload (never `argv`/env); MCP responses never expose credentials, sessions, `internal_secret`, or local paths; logs and diagnostics scrub all sensitive tokens.
- **Safe media execution**: Strict HTTPS YouTube URL allowlist, array-argv subprocess execution (`shell=False`) with process-group teardown, and `0700` per-job temp workspaces swept on completion/startup.
- **Human-in-the-loop & zero telemetry**: Accounts default to `approval_required` before Instagram upload, with no analytics or remote reporting.

## Historical Credential Exposure Notice (Commit `17d2386`)

Plaintext Instagram passwords were previously committed in `config.py` at commit `17d2386`. Although removed from the working tree and `.gitignore`d, it remains in git history until purged:

1. Rotate passwords for every account previously listed in `config.py` and enable TOTP 2FA.
2. Purge `config.py` from git history before publishing or mirroring:
   ```bash
   git filter-repo --path config.py --invert-paths
   git push --force-with-lease origin main
   ```
3. Invalidate any forks or caches if pushed to a public remote.
