from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from tests.conftest import REPO_ROOT, free_port


class MockVaultServer:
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
                self._send_json(
                    404,
                    {"error": {"code": "NOT_FOUND", "message": "not found", "details": {}}},
                )

            def do_POST(self) -> None:
                if not self._check_secret():
                    return
                length = int(self.headers.get("Content-Length", "0"))
                if length > 0:
                    self.rfile.read(length)
                self._send_json(
                    404,
                    {"error": {"code": "ACCOUNT_NOT_FOUND", "message": "missing", "details": {}}},
                )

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


class RunningSidecar:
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
        self.internal_port = internal_port or free_port()
        self.mcp_port = mcp_port or free_port()
        self.vault = MockVaultServer(internal_secret, initial_token)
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
            [sys.executable, "-m", "sidecar.main"],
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
                    stderr = (
                        self.proc.stderr.read().decode("utf-8", errors="replace")
                        if self.proc.stderr
                        else ""
                    )
                    raise RuntimeError(
                        f"Sidecar exited early (rc={self.proc.returncode}): {stderr}"
                    )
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


def mcp_rpc(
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


def open_ro_sqlite(db_path: Path) -> sqlite3.Connection:
    encoded = quote(str(db_path.resolve()), safe="/-_.~")
    conn = sqlite3.connect(f"file:{encoded}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn
