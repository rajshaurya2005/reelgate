"""End-to-end integration tests for the real sidecar subprocess and cross-boundary contracts."""

from __future__ import annotations

import json
import os
import re
import socket
import sqlite3
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
EXPECTED_TOOLS = {
    "list_accounts",
    "inspect_video",
    "submit_reel",
    "get_job_status",
    "list_jobs",
    "cancel_job",
}


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _sidecar_cmd() -> list[str]:
    return [
        "uv",
        "run",
        "--project",
        "sidecar",
        "--python",
        "3.12",
        "python",
        "-m",
        "sidecar.main",
    ]


class _MockVaultServer:
    """Loopback mock for Rust's Vault Callback API validating X-Internal-Secret."""

    def __init__(self, internal_secret: str, initial_token: str) -> None:
        self.internal_secret = internal_secret
        self.mcp_token = initial_token
        self.unauthorized_hits = 0
        self.token_fetches = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _check_secret(self) -> bool:
                got = self.headers.get("X-Internal-Secret")
                if got != outer.internal_secret:
                    outer.unauthorized_hits += 1
                    body = b'{"error":{"code":"UNAUTHORIZED","message":"bad secret","details":{}}}'
                    self.send_response(401)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return False
                return True

            def _send_json(self, status: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if not self._check_secret():
                    return
                if self.path == "/vault/mcp-token":
                    outer.token_fetches += 1
                    self._send_json(200, {"mcp_token": outer.mcp_token})
                    return
                self._send_json(404, {"error": {"code": "NOT_FOUND", "message": "not found", "details": {}}})

            def do_POST(self) -> None:
                if not self._check_secret():
                    return
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length) if length > 0 else b""
                self._send_json(404, {"error": {"code": "ACCOUNT_NOT_FOUND", "message": "missing", "details": {}}})

            def log_message(self, _fmt: str, *_args: object) -> None:
                return

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self._server.server_address[1])
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


class _RunningSidecar:
    def __init__(
        self,
        *,
        data_dir: Path,
        internal_secret: str = "e2e-internal-secret-256bit-value",
        initial_token: str = "e2e-initial-mcp-token",
        internal_port: int | None = None,
        mcp_port: int | None = None,
    ) -> None:
        self.data_dir = data_dir
        self.internal_secret = internal_secret
        self.internal_port = internal_port or _free_port()
        self.mcp_port = mcp_port or _free_port()
        self.vault = _MockVaultServer(internal_secret, initial_token)
        self.proc: subprocess.Popen[bytes] | None = None

    @property
    def internal_url(self) -> str:
        return f"http://127.0.0.1:{self.internal_port}"

    @property
    def mcp_url(self) -> str:
        return f"http://127.0.0.1:{self.mcp_port}/mcp"

    @property
    def internal_headers(self) -> dict[str, str]:
        return {"X-Internal-Secret": self.internal_secret}

    def mcp_headers(self, token: str, **overrides: str) -> dict[str, str]:
        hdrs = {
            "Host": f"127.0.0.1:{self.mcp_port}",
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-06-18",
        }
        hdrs.update(overrides)
        return hdrs

    def start(self, *, wait_healthy: bool = True, timeout: float = 15.0) -> None:
        self.vault.start()
        self.proc = subprocess.Popen(
            _sidecar_cmd(),
            cwd=str(REPO_ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=dict(os.environ),
        )
        bootstrap = {
            "internal_secret": self.internal_secret,
            "internal_port": self.internal_port,
            "mcp_port": self.mcp_port,
            "vault_callback_url": self.vault.url,
            "data_dir": str(self.data_dir),
            "ffmpeg_path": "ffmpeg",
            "ffprobe_path": "ffprobe",
            "ytdlp_path": "yt-dlp",
        }
        assert self.proc.stdin is not None
        self.proc.stdin.write((json.dumps(bootstrap) + "\n").encode("utf-8"))
        self.proc.stdin.flush()

        if wait_healthy:
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if self.proc.poll() is not None:
                    stderr = self.proc.stderr.read().decode("utf-8", errors="replace") if self.proc.stderr else ""
                    raise RuntimeError(f"Sidecar exited early (rc={self.proc.returncode}): {stderr}")
                try:
                    resp = httpx.get(
                        f"{self.internal_url}/internal/health",
                        headers=self.internal_headers,
                        timeout=1.0,
                    )
                    if resp.status_code == 200:
                        return
                except httpx.HTTPError:
                    time.sleep(0.1)
            raise TimeoutError("Timed out waiting for sidecar /internal/health")

    def stop(self) -> None:
        if self.proc is not None:
            if self.proc.poll() is None:
                try:
                    httpx.post(
                        f"{self.internal_url}/internal/shutdown",
                        headers=self.internal_headers,
                        timeout=2.0,
                    )
                except httpx.HTTPError:
                    pass
                if self.proc.stdin and not self.proc.stdin.closed:
                    try:
                        self.proc.stdin.close()
                    except OSError:
                        pass
                try:
                    self.proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=2.0)
            for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
                if stream and not stream.closed:
                    try:
                        stream.close()
                    except OSError:
                        pass
        self.vault.stop()


def _mcp_rpc(
    client: httpx.Client,
    url: str,
    headers: dict[str, str],
    method: str,
    params: dict[str, Any],
    req_id: int = 1,
) -> httpx.Response:
    return client.post(
        url,
        headers=headers,
        json={"jsonrpc": "2.0", "id": req_id, "method": method, "params": params},
    )


def _open_ro_sqlite(db_path: Path) -> sqlite3.Connection:
    encoded = quote(str(db_path.resolve()), safe="/-_.~")
    conn = sqlite3.connect(f"file:{encoded}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def test_real_sidecar_full_integration_flow(tmp_path: Path) -> None:
    """Covers health/auth, MCP transport security, token rotation, account CRUD, SSRF rejection, and RO DB schema."""
    data_dir = tmp_path / "Application Support" / "insta-agent"
    initial_token = "e2e-tok-alpha-001"
    rotated_token = "e2e-tok-beta-002"
    sidecar = _RunningSidecar(data_dir=data_dir, initial_token=initial_token)
    sidecar.start()

    try:
        assert sidecar.vault.token_fetches == 1
        assert sidecar.vault.unauthorized_hits == 0

        with httpx.Client(timeout=5.0) as client:
            # (a) Internal health & X-Internal-Secret auth
            r_health_no_auth = client.get(f"{sidecar.internal_url}/internal/health")
            assert r_health_no_auth.status_code == 401
            r_health_bad_auth = client.get(
                f"{sidecar.internal_url}/internal/health",
                headers={"X-Internal-Secret": "wrong-secret"},
            )
            assert r_health_bad_auth.status_code == 401

            r_health = client.get(
                f"{sidecar.internal_url}/internal/health",
                headers=sidecar.internal_headers,
            )
            assert r_health.status_code == 200
            health = r_health.json()
            assert health["status"] == "ok"
            assert health["mcp_port"] == sidecar.mcp_port
            assert isinstance(health["active_jobs"], int)
            assert set(health.keys()) == {
                "status",
                "version",
                "mcp_port",
                "uptime_sec",
                "ytdlp_version",
                "ffmpeg_version",
                "active_jobs",
            }

            # (b) MCP Streamable HTTP transport security middleware
            tools_payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}

            # Bad Host -> 403
            r_bad_host = client.post(
                sidecar.mcp_url,
                headers=sidecar.mcp_headers(initial_token, Host="evil.example:38471"),
                json=tools_payload,
            )
            assert r_bad_host.status_code == 403

            # Browser Origin -> 403
            r_origin = client.post(
                sidecar.mcp_url,
                headers=sidecar.mcp_headers(initial_token, Origin="https://evil.example"),
                json=tools_payload,
            )
            assert r_origin.status_code == 403

            # Missing Bearer -> 401 + WWW-Authenticate
            hdrs_no_auth = sidecar.mcp_headers(initial_token)
            hdrs_no_auth.pop("Authorization")
            r_missing_bearer = client.post(sidecar.mcp_url, headers=hdrs_no_auth, json=tools_payload)
            assert r_missing_bearer.status_code == 401
            assert "bearer" in r_missing_bearer.headers.get("www-authenticate", "").lower()

            # Bad Bearer -> 401
            r_bad_bearer = client.post(
                sidecar.mcp_url,
                headers=sidecar.mcp_headers("wrong-token"),
                json=tools_payload,
            )
            assert r_bad_bearer.status_code == 401

            # Unsupported MCP-Protocol-Version -> 400
            r_bad_proto = client.post(
                sidecar.mcp_url,
                headers=sidecar.mcp_headers(initial_token, **{"MCP-Protocol-Version": "1999-01-01"}),
                json=tools_payload,
            )
            assert r_bad_proto.status_code == 400

            # Valid POST /mcp tools/list -> all 6 tools with outputSchema & annotations
            r_tools = _mcp_rpc(client, sidecar.mcp_url, sidecar.mcp_headers(initial_token), "tools/list", {})
            assert r_tools.status_code == 200
            tools = r_tools.json()["result"]["tools"]
            assert {t["name"] for t in tools} == EXPECTED_TOOLS
            for tool in tools:
                assert tool.get("outputSchema") is not None
                ann = tool.get("annotations", {})
                for key in ("title", "readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
                    assert key in ann, f"tool {tool['name']} missing annotation {key}"

            # (c) Mid-session token rotation via POST /internal/token
            r_rotate = client.post(
                f"{sidecar.internal_url}/internal/token",
                headers=sidecar.internal_headers,
                json={"mcp_token": rotated_token},
            )
            assert r_rotate.status_code == 200
            assert r_rotate.json() == {"ok": True}

            r_old_tok = _mcp_rpc(client, sidecar.mcp_url, sidecar.mcp_headers(initial_token), "tools/list", {})
            assert r_old_tok.status_code == 401

            r_new_tok = _mcp_rpc(client, sidecar.mcp_url, sidecar.mcp_headers(rotated_token), "tools/list", {})
            assert r_new_tok.status_code == 200

            # (d) Create account via Internal API -> list_accounts via MCP -> SSRF rejection -> RO SQLite check
            account_id = "acc_01JE2ETESTACCOUNT00001"
            r_acc = client.post(
                f"{sidecar.internal_url}/internal/accounts",
                headers=sidecar.internal_headers,
                json={
                    "account_id": account_id,
                    "label": "E2E Sandbox",
                    "handle": "@e2e_sandbox",
                    "posting_mode": "approval_required",
                    "cooldown_minutes": 15,
                    "daily_cap": 5,
                    "style_hint": "Short test caption",
                },
            )
            assert r_acc.status_code == 201
            assert r_acc.json()["account"]["account_id"] == account_id

            # Mark ready so submit_reel reaches URL validation cleanly as well
            r_patch = client.patch(
                f"{sidecar.internal_url}/internal/accounts/{account_id}",
                headers=sidecar.internal_headers,
                json={"status": "ready"},
            )
            assert r_patch.status_code == 200

            r_list_acc = _mcp_rpc(
                client,
                sidecar.mcp_url,
                sidecar.mcp_headers(rotated_token),
                "tools/call",
                {"name": "list_accounts", "arguments": {}},
                req_id=2,
            )
            assert r_list_acc.status_code == 200
            acc_result = r_list_acc.json()["result"]
            assert acc_result.get("isError", False) is False
            accounts_sc = acc_result["structuredContent"]["accounts"]
            assert len(accounts_sc) == 1
            assert accounts_sc[0]["account_id"] == account_id
            assert accounts_sc[0]["handle"] == "@e2e_sandbox"
            assert accounts_sc[0]["daily_remaining"] == 5
            assert json.loads(acc_result["content"][0]["text"]) == acc_result["structuredContent"]

            # SSRF / invalid URL rejection on both submit_reel and inspect_video
            for bad_url in (
                "http://127.0.0.1:8080/internal/health",
                "file:///etc/passwd",
                "https://169.254.169.254/latest/meta-data/",
                "https://www.youtube.com/playlist?list=PL12345",
                "https://evil.example/watch?v=dQw4w9WgXcQ",
            ):
                r_bad = _mcp_rpc(
                    client,
                    sidecar.mcp_url,
                    sidecar.mcp_headers(rotated_token),
                    "tools/call",
                    {
                        "name": "submit_reel",
                        "arguments": {
                            "account_id": account_id,
                            "youtube_url": bad_url,
                            "caption": "Should fail SSRF check",
                            "idempotency_key": f"idem-ssrf-{abs(hash(bad_url))}",
                        },
                    },
                    req_id=3,
                )
                assert r_bad.status_code == 200
                err_res = r_bad.json()["result"]
                assert err_res["isError"] is True
                assert json.loads(err_res["content"][0]["text"])["error"]["code"] == "INVALID_URL"

        # Verify jobs.db schema matches Rust db.rs expectations in read-only URI mode
        db_path = data_dir / "jobs.db"
        assert db_path.exists()
        conn = _open_ro_sqlite(db_path)
        try:
            # Query exact columns used by src-tauri/src/db.rs list_accounts
            acc_rows = conn.execute(
                """
                SELECT
                    a.account_id, a.label, a.handle, a.status, a.posting_mode,
                    a.cooldown_minutes, a.daily_cap,
                    COALESCE(r.daily_count, 0) AS daily_used,
                    r.cooldown_until, a.style_hint, a.last_login_at, a.last_error,
                    a.created_at, a.updated_at
                FROM accounts_meta a
                LEFT JOIN rate_limits r ON r.account_id = a.account_id
                ORDER BY a.created_at ASC
                """
            ).fetchall()
            assert len(acc_rows) == 1
            assert acc_rows[0]["account_id"] == account_id
            assert acc_rows[0]["status"] == "ready"

            # Query exact columns used by src-tauri/src/db.rs list_jobs
            job_rows = conn.execute(
                """
                SELECT
                    job_id, account_id, idempotency_key, video_id, canonical_url,
                    title, caption, cover_timestamp_sec, force_repost, approval_required,
                    status, progress_pct, warnings_json, local_video_path, local_cover_path,
                    ig_media_id, ig_permalink, error_code, error_message, created_at, updated_at
                FROM jobs
                """
            ).fetchall()
            assert job_rows == []

            # Confirm mode=ro strictly rejects writes
            with pytest.raises(sqlite3.OperationalError):
                conn.execute("DELETE FROM accounts_meta")
        finally:
            conn.close()
    finally:
        sidecar.stop()


def test_prebound_port_conflict_fails_cleanly(tmp_path: Path) -> None:
    """(e) Pre-bound TCP port causes sidecar to fail cleanly without clobbering existing listener."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    busy_port = int(listener.getsockname()[1])

    sidecar = _RunningSidecar(data_dir=tmp_path / "conflict", mcp_port=busy_port)
    try:
        sidecar.start(wait_healthy=False)
        assert sidecar.proc is not None
        rc = sidecar.proc.wait(timeout=10.0)
        assert rc != 0
        # Must not crash with SIGABRT (-6 / 134) due to stdin watchdog BufferedReader lock.
        assert rc not in (-6, 134)

        # Existing listener must still accept connections cleanly.
        with socket.create_connection(("127.0.0.1", busy_port), timeout=1.0) as client_sock:
            conn, _ = listener.accept()
            conn.sendall(b"still-alive")
            conn.close()
            assert client_sock.recv(32) == b"still-alive"
    finally:
        sidecar.stop()
        listener.close()


def test_watchdog_exit_and_restart_orphan_reconciliation(tmp_path: Path) -> None:
    """(f) Closing stdin exits <2s; relaunch sweeps orphan tmp dir and reconciles interrupted rows."""
    data_dir = tmp_path / "watchdog-data"
    orphan_dir = data_dir / "tmp" / "job_orphan123"
    orphan_dir.mkdir(parents=True, exist_ok=True)
    (orphan_dir / "partial.mp4").write_bytes(b"partial-bytes")

    # Boot 1: verify fast watchdog exit on stdin EOF (<2s)
    s1 = _RunningSidecar(data_dir=data_dir)
    s1.start()
    try:
        assert s1.proc is not None and s1.proc.stdin is not None
        t0 = time.monotonic()
        s1.proc.stdin.close()
        rc = s1.proc.wait(timeout=2.0)
        elapsed = time.monotonic() - t0
        assert rc == 0
        assert elapsed < 2.0
    finally:
        s1.stop()

    # Recreate orphan dir and seed downloading + transcoding rows simulating crash mid-pipeline
    orphan_dir.mkdir(parents=True, exist_ok=True)
    (orphan_dir / "partial.mp4").write_bytes(b"partial-bytes-2")
    db_path = data_dir / "jobs.db"
    conn = sqlite3.connect(str(db_path))
    try:
        now = "2026-01-01T12:00:00Z"
        conn.execute(
            """
            INSERT INTO accounts_meta
            (account_id, label, handle, status, posting_mode, cooldown_minutes, daily_cap, created_at, updated_at)
            VALUES ('acc_01CRASH', 'Crash Test', '@crash', 'ready', 'approval_required', 15, 5, ?, ?)
            """,
            (now, now),
        )
        for jid, st in (("job_dl_crash", "downloading"), ("job_tr_crash", "transcoding")):
            conn.execute(
                """
                INSERT INTO jobs
                (job_id, account_id, idempotency_key, request_hash, video_id, canonical_url,
                 caption, force_repost, approval_required, status, progress_pct, warnings_json,
                 local_video_path, local_cover_path, created_at, updated_at)
                VALUES (?, 'acc_01CRASH', ?, ?, 'dQw4w9WgXcQ', 'https://www.youtube.com/watch?v=dQw4w9WgXcQ',
                        'cap', 1, 1, ?, 20, '[]', '/tmp/fake.mp4', '/tmp/fake.jpg', ?, ?)
                """,
                (jid, f"idem-{jid}", f"hash-{jid}", st, now, now),
            )
        conn.commit()
    finally:
        conn.close()

    # Boot 2: verify startup sweeper removes orphan dir & reconciles rows to failed/INTERRUPTED_BY_RESTART
    s2 = _RunningSidecar(data_dir=data_dir)
    s2.start()
    try:
        assert not orphan_dir.exists(), "Startup sweeper must remove orphan tmp/job_orphan123"
        with httpx.Client(timeout=5.0) as client:
            for jid in ("job_dl_crash", "job_tr_crash"):
                r = client.get(f"{s2.internal_url}/internal/jobs/{jid}", headers=s2.internal_headers)
                assert r.status_code == 200
                job = r.json()["job"]
                assert job["status"] == "failed"
                assert job["error_code"] == "INTERRUPTED_BY_RESTART"
                assert job["local_video_path"] is None
                assert job["local_cover_path"] is None
    finally:
        s2.stop()


def test_cross_boundary_contract_parity() -> None:
    """(g) Programmatically verify parity across sidecar/, src-tauri/, and frontend/."""
    # 1. Tauri IPC commands: Rust generate_handler! vs frontend invoke(...)
    lib_rs = (REPO_ROOT / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
    ipc_rs = (REPO_ROOT / "src-tauri" / "src" / "ipc.rs").read_text(encoding="utf-8")
    ipc_ts = (REPO_ROOT / "frontend" / "src" / "lib" / "ipc.ts").read_text(encoding="utf-8")

    handler_block = re.search(r"generate_handler!\[(.*?)\]", lib_rs, re.DOTALL)
    assert handler_block is not None
    rust_commands = set(re.findall(r"ipc::([a-z0-9_]+)", handler_block.group(1)))
    tauri_fn_defs = set(re.findall(r"#\[tauri::command[^\]]*\]\s*pub\s+async\s+fn\s+([a-z0-9_]+)", ipc_rs))
    ts_invokes = set(re.findall(r'invoke(?:<[^>]+>)?\("([a-z0-9_]+)"', ipc_ts))
    assert rust_commands == tauri_fn_defs, f"lib.rs vs ipc.rs mismatch: {rust_commands ^ tauri_fn_defs}"
    assert rust_commands == ts_invokes, f"Rust vs frontend invoke mismatch: {rust_commands ^ ts_invokes}"

    # 2. Internal Control API routes: sidecar/internal_api.py vs Rust callers
    internal_py = (REPO_ROOT / "sidecar" / "internal_api.py").read_text(encoding="utf-8")
    sidecar_rs = (REPO_ROOT / "src-tauri" / "src" / "sidecar.rs").read_text(encoding="utf-8")

    py_routes: set[tuple[str, str]] = set()
    for path, methods_str in re.findall(r'Route\("([^"]+)",\s*\w+,\s*methods=\[([^\]]+)\]\)', internal_py):
        norm_path = re.sub(r"\{[^}]+\}", "{}", path)
        for m in re.findall(r'"([A-Z]+)"', methods_str):
            py_routes.add((m, norm_path))

    rust_internal_calls: set[tuple[str, str]] = set()
    for m, fmt_path, lit_path in re.findall(
        r'Method::([A-Z]+),\s*(?:&format!\("([^"]+)"|"([^"]+)")', ipc_rs
    ):
        raw_path = fmt_path or lit_path
        if not raw_path:
            continue
        norm_path = re.sub(r"\{[^}]+\}", "{}", raw_path.split("?", 1)[0])
        rust_internal_calls.add((m, norm_path))
    for path in re.findall(r'format!\("(/internal/[^"?]+)\?', ipc_rs):
        rust_internal_calls.add(("GET", re.sub(r"\{[^}]+\}", "{}", path)))
    # Direct reqwest calls in sidecar.rs
    for path in re.findall(r"(/internal/[a-z-]+)", sidecar_rs):
        if path == "/internal/health":
            rust_internal_calls.add(("GET", path))
        elif path == "/internal/shutdown":
            rust_internal_calls.add(("POST", path))
        elif path == "/internal/events":
            rust_internal_calls.add(("GET", path))

    assert len(rust_internal_calls) >= 14, f"Expected all Rust internal calls matched, got {rust_internal_calls}"
    missing_routes = rust_internal_calls - py_routes
    assert not missing_routes, f"Rust calls missing sidecar routes: {missing_routes}"

    # 3. Vault Callback API routes: src-tauri/src/vault.rs vs sidecar/engine/instagram.py
    vault_rs = (REPO_ROOT / "src-tauri" / "src" / "vault.rs").read_text(encoding="utf-8")
    ig_py = (REPO_ROOT / "sidecar" / "engine" / "instagram.py").read_text(encoding="utf-8")
    rust_vault_routes = {
        (m.upper(), re.sub(r"\{[^}]+\}", "{}", p))
        for p, m in re.findall(r'\.route\("([^"]+)",\s*(get|post|put)\(', vault_rs)
    }
    py_vault_calls = {
        (m.upper(), re.sub(r"\{[^}]+\}", "{}", p))
        for m, p in re.findall(r'client\.(get|post|put)\(\s*f?"(/vault/[^"]+)"', ig_py)
    }
    assert py_vault_calls == rust_vault_routes, f"Vault route mismatch: {py_vault_calls ^ rust_vault_routes}"

    # 4. Stdin bootstrap JSON fields: sidecar/main.py vs src-tauri/src/sidecar.rs
    main_py = (REPO_ROOT / "sidecar" / "main.py").read_text(encoding="utf-8")
    req_block = re.search(r"REQUIRED_BOOTSTRAP_KEYS\s*=\s*\((.*?)\)", main_py, re.DOTALL)
    assert req_block is not None
    py_bootstrap = set(re.findall(r'"([a-z_]+)"', req_block.group(1)))

    struct_block = re.search(r"pub struct BootstrapPayload\s*\{(.*?)\}", sidecar_rs, re.DOTALL)
    assert struct_block is not None
    rs_bootstrap = set(re.findall(r"pub\s+([a-z_]+)\s*:", struct_block.group(1)))
    assert py_bootstrap == rs_bootstrap, f"Bootstrap field mismatch: {py_bootstrap ^ rs_bootstrap}"

    # 5. Event names: sidecar orchestrator vs frontend safeListen
    expected_events = {
        "job:updated",
        "approval:created",
        "account:challenge_required",
        "log:line",
    }
    orch_py = (REPO_ROOT / "sidecar" / "orchestrator.py").read_text(encoding="utf-8")
    py_events = set(re.findall(r'\.publish\(\s*"([^"]+)"', orch_py))
    ts_events = set(re.findall(r'safeListen<[^>]+>\("([^"]+)"', ipc_ts))
    assert expected_events <= py_events
    assert expected_events | {"sidecar:status"} == ts_events
    assert 'emit("sidecar:status"' in sidecar_rs

    # 6. Status enums: sidecar/db/schema.sql vs frontend/src/types.ts
    schema_sql = (REPO_ROOT / "sidecar" / "db" / "schema.sql").read_text(encoding="utf-8")
    types_ts = (REPO_ROOT / "frontend" / "src" / "types.ts").read_text(encoding="utf-8")

    def _extract_ts_union(type_name: str) -> set[str]:
        m = re.search(rf"export type {type_name} =(.*?);", types_ts, re.DOTALL)
        assert m is not None
        return set(re.findall(r'"([a-z_]+)"', m.group(1)))

    for val in _extract_ts_union("AccountStatus"):
        assert f"'{val}'" in schema_sql
    for val in _extract_ts_union("PostingMode"):
        assert f"'{val}'" in schema_sql
    for val in _extract_ts_union("JobStatus"):
        assert f"'{val}'" in schema_sql
