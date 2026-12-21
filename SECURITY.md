# Security Policy

## Supported Versions

| Version | Supported |
|---|---|
| `0.1.x` | Yes |
| `< 0.1.0` | No |

## Reporting a Vulnerability

Please **do not** open public GitHub issues for security vulnerabilities.

Report vulnerabilities privately through GitHub Security Advisories:
- [https://github.com/rajshaurya2005/reelgate/security/advisories/new](https://github.com/rajshaurya2005/reelgate/security/advisories/new)

Include:
- Affected component (`sidecar/`, `src-tauri/`, `frontend/`, or packaging script)
- Steps to reproduce or a minimal proof of concept
- Expected impact and any suggested remediation

Maintainers will acknowledge reports promptly and coordinate disclosure and fixes privately.

## Security Model

reelgate is designed as a local-first, defense-in-depth desktop application:

- **Strict loopback binding**: All local listeners (MCP server, Internal Control API, Rust Vault Callback API) bind exclusively to `127.0.0.1` — never `0.0.0.0` or `::`. Client configuration snippets always emit `127.0.0.1`.
- **Ordered MCP transport security**: Every request to `/mcp` enforces `Host` allowlist (`127.0.0.1:<port>` / `localhost:<port>`) → `Origin` rejection (`403`) → constant-time Bearer token check (`401`) → `MCP-Protocol-Version` validation (`400`).
- **Encrypted local credential vault**: The Rust host is the sole owner of `vault.bin` (`0600`), encrypted with AES-256-GCM (random 96-bit nonce per write, atomic temp-file swap) using a master DEK stored in the OS Keychain (`com.reelgate.vault` / `master-dek`).
- **Zero secret exposure to AI agents**: MCP responses expose only opaque IDs (`acc_<ulid>`, `job_<ulid>`), metadata, and sanitized status — never passwords, TOTP seeds, session JSON, `internal_secret`, or local filesystem paths.
- **No secrets in argv or environment**: Per-boot `internal_secret` and paths are passed to the Python sidecar over a single-line `stdin` JSON payload; closing `stdin` triggers immediate exit (`os._exit(0)`).
- **Approval-gated by default**: Accounts default to `approval_required`, requiring explicit user confirmation in the desktop UI before uploading to Instagram.
- **Zero telemetry**: No analytics, tracking, or remote reporting endpoints exist.
- **URL allowlist & SSRF defense**: Only `https://` URLs targeting `youtube.com`, `www.youtube.com`, `m.youtube.com`, or `youtu.be` with valid 11-character video IDs are accepted.
- **Array-argv subprocess execution**: `yt-dlp`, `ffprobe`, and `ffmpeg` are always invoked with explicit argument arrays (`shell=False`) and process-group teardown on cancellation.
- **Workspace path containment**: Per-job temp directories (`<data_dir>/tmp/job_<ulid>/`, mode `0700`) enforce strict containment checks and are swept on startup, rejection, cancellation, and completion.
- **Log & diagnostic redaction**: Both Rust and Python scrub `Authorization`, `X-Internal-Secret`, passwords, `totp_seed`, cookies, `sessionid`, and `authorization_data` from logs, errors, and exported diagnostics.

## Historical Credential Exposure Notice (Commit `17d2386`)

Plaintext Instagram passwords were previously committed in `config.py` at commit `17d2386`. Although `config.py` has been removed from the working tree and added to `.gitignore`, it remains in git history until purged:

1. **Rotate passwords immediately** for every Instagram account previously listed in `config.py` at commit `17d2386` and enable TOTP 2FA.
2. Purge `config.py` from git history before publishing or mirroring this repository:
   ```bash
   git filter-repo --path config.py --invert-paths
   git push --force-with-lease origin main
   ```
3. Invalidate any forks or caches if the historical commit was ever pushed to a public remote.
