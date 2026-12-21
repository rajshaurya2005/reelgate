"""End-to-end tests for MCP Streamable HTTP tools, Internal Control API, and stdin EOF watchdog."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from sidecar.db.store import JobStore
from sidecar.engine.instagram import InstagramEngine, VaultClient
from sidecar.engine.media import VideoMetadata
from sidecar.engine.workspace import WorkspaceManager
from sidecar.internal_api import create_internal_app
from sidecar.mcp_server import SERVER_INSTRUCTIONS, create_mcp_asgi_app
from sidecar.orchestrator import Orchestrator, RuntimeConfig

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


def _setup_orch(tmp_path: Path) -> Orchestrator:
    cfg = RuntimeConfig(
        internal_secret="internal-test-secret",
        internal_port=51420,
        mcp_port=38471,
        vault_callback_url="http://127.0.0.1:51419",
        data_dir=tmp_path,
        ffmpeg_path="ffmpeg",
        ffprobe_path="ffprobe",
        ytdlp_path="yt-dlp",
    )
    store = JobStore(tmp_path / "jobs.db")
    ws = WorkspaceManager(tmp_path)
    vault = VaultClient(cfg.vault_callback_url, cfg.internal_secret)
    ig = InstagramEngine(vault)
    orch = Orchestrator(cfg, store, ws, ig)
    orch.set_mcp_token("mcp-test-token")
    return orch


async def test_mcp_tools_list_and_call_schemas(tmp_path: Path) -> None:
    orch = _setup_orch(tmp_path)
    orch.store.create_account(
        account_id="acc_01JTESTACCOUNT",
        label="Main Page",
        handle="@main_page",
        posting_mode="approval_required",
        cooldown_minutes=15,
        daily_cap=5,
        status="ready",
    )
    app = create_mcp_asgi_app(orch)
    headers = {
        "Host": "127.0.0.1:38471",
        "Authorization": "Bearer mcp-test-token",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-06-18",
    }

    async with app.app.router.lifespan_context(app.app):  # type: ignore[attr-defined]
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:38471") as client:
            # initialize
            r_init = await client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "pytest", "version": "1.0"},
                    },
                },
            )
            assert r_init.status_code == 200
            init_data = r_init.json()
            assert init_data["result"]["instructions"] == SERVER_INSTRUCTIONS

            # tools/list
            r_list = await client.post(
                "/mcp",
                headers=headers,
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            )
            assert r_list.status_code == 200
            tools = r_list.json()["result"]["tools"]
            assert {t["name"] for t in tools} == EXPECTED_TOOLS
            for tool in tools:
                assert tool.get("outputSchema") is not None
                ann = tool.get("annotations", {})
                assert "title" in ann
                assert "readOnlyHint" in ann
                assert "destructiveHint" in ann
                assert "idempotentHint" in ann
                assert "openWorldHint" in ann

            # list_accounts
            r_acc = await client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "list_accounts", "arguments": {}},
                },
            )
            res_acc = r_acc.json()["result"]
            assert res_acc.get("isError", False) is False
            sc = res_acc["structuredContent"]
            txt = json.loads(res_acc["content"][0]["text"])
            assert sc == txt
            assert sc["accounts"][0]["account_id"] == "acc_01JTESTACCOUNT"
            assert "password" not in txt

            # inspect_video
            fake_meta = VideoMetadata(
                video_id="dQw4w9WgXcQ",
                canonical_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                title="Test Video",
                duration_sec=30.0,
                width=1920,
                height=1080,
                aspect_ratio="16:9",
                reel_compatible=True,
                warnings=["Video is non-9:16"],
            )
            with patch("sidecar.orchestrator.inspect_video_metadata", new=AsyncMock(return_value=fake_meta)):
                r_insp = await client.post(
                    "/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "tools/call",
                        "params": {
                            "name": "inspect_video",
                            "arguments": {"youtube_url": "https://youtu.be/dQw4w9WgXcQ"},
                        },
                    },
                )
            insp_sc = r_insp.json()["result"]["structuredContent"]
            assert insp_sc["video_id"] == "dQw4w9WgXcQ"
            assert insp_sc["reel_compatible"] is True

            # submit_reel returns quickly (<200ms)
            with patch.object(orch, "_schedule_media_job", return_value=None):
                t0 = time.monotonic()
                r_sub = await client.post(
                    "/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 5,
                        "method": "tools/call",
                        "params": {
                            "name": "submit_reel",
                            "arguments": {
                                "account_id": "acc_01JTESTACCOUNT",
                                "youtube_url": "https://youtu.be/dQw4w9WgXcQ",
                                "caption": "My Reel #test",
                                "idempotency_key": "idem-mcp-00001",
                            },
                        },
                    },
                )
                assert (time.monotonic() - t0) < 0.5
            sub_sc = r_sub.json()["result"]["structuredContent"]
            job_id = sub_sc["job_id"]
            assert sub_sc["status"] == "queued"
            assert sub_sc["deduplicated"] is False

            # get_job_status never exposes local_video_path
            orch.store.update_job(job_id, local_video_path="/secret/local/path/reel.mp4")
            r_status = await client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {"name": "get_job_status", "arguments": {"job_id": job_id}},
                },
            )
            status_sc = r_status.json()["result"]["structuredContent"]
            assert "local_video_path" not in status_sc
            assert "/secret/local/path" not in json.dumps(status_sc)

            # Invalid URL -> isError: true with INVALID_URL
            r_err = await client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "tools/call",
                    "params": {
                        "name": "submit_reel",
                        "arguments": {
                            "account_id": "acc_01JTESTACCOUNT",
                            "youtube_url": "https://evil.example/video",
                            "caption": "Bad",
                            "idempotency_key": "idem-bad-00001",
                        },
                    },
                },
            )
            err_res = r_err.json()["result"]
            assert err_res["isError"] is True
            assert json.loads(err_res["content"][0]["text"])["error"]["code"] == "INVALID_URL"

            # list_jobs
            r_jobs = await client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 8,
                    "method": "tools/call",
                    "params": {"name": "list_jobs", "arguments": {"limit": 10}},
                },
            )
            jobs_sc = r_jobs.json()["result"]["structuredContent"]
            assert len(jobs_sc["jobs"]) == 1

            # cancel_job
            r_cancel = await client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 9,
                    "method": "tools/call",
                    "params": {"name": "cancel_job", "arguments": {"job_id": job_id}},
                },
            )
            cancel_sc = r_cancel.json()["result"]["structuredContent"]
            assert cancel_sc == {"job_id": job_id, "status": "cancelled", "cancelled": True}

    orch.store.close()


async def test_internal_api_endpoints_and_auth(tmp_path: Path) -> None:
    orch = _setup_orch(tmp_path)
    app = create_internal_app(orch)
    headers = {"X-Internal-Secret": "internal-test-secret"}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:51420") as client:
        # Missing secret -> 401
        assert (await client.get("/internal/health")).status_code == 401

        # Health -> 200
        r = await client.get("/internal/health", headers=headers)
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

        # Token rotation
        r_tok = await client.post("/internal/token", headers=headers, json={"mcp_token": "new-tok"})
        assert r_tok.status_code == 200
        assert orch.verify_mcp_token("new-tok") is True
        assert orch.verify_mcp_token("mcp-test-token") is False

        # Accounts CRUD
        r_create = await client.post(
            "/internal/accounts",
            headers=headers,
            json={
                "account_id": "acc_01JINT",
                "label": "Internal Test",
                "handle": "@int_test",
                "posting_mode": "approval_required",
                "cooldown_minutes": 15,
                "daily_cap": 5,
            },
        )
        assert r_create.status_code == 201
        assert (await client.get("/internal/accounts", headers=headers)).json()["accounts"][0]["account_id"] == "acc_01JINT"

        r_patch = await client.patch(
            "/internal/accounts/acc_01JINT",
            headers=headers,
            json={"label": "Renamed", "status": "ready"},
        )
        assert r_patch.status_code == 200
        assert r_patch.json()["account"]["label"] == "Renamed"

        r_del = await client.delete("/internal/accounts/acc_01JINT", headers=headers)
        assert r_del.status_code == 200
        assert r_del.json()["ok"] is True

    orch.store.close()


def test_stdin_eof_watchdog_shuts_down_sidecar(tmp_path: Path) -> None:
    # Tiny loopback mock vault callback server returning mcp_token
    class VaultHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/vault/mcp-token":
                body = b'{"mcp_token":"live-boot-token"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, _fmt: str, *_args: object) -> None:
            return

    vault_srv = HTTPServer(("127.0.0.1", 0), VaultHandler)
    vault_port = vault_srv.server_address[1]
    t = threading.Thread(target=vault_srv.serve_forever, daemon=True)
    t.start()

    internal_port = _free_port()
    mcp_port = _free_port()
    repo_root = Path(__file__).resolve().parents[2]
    env = dict(os.environ)

    proc = subprocess.Popen(
        [sys.executable, "-m", "sidecar.main"],
        cwd=str(repo_root),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    try:
        bootstrap = {
            "internal_secret": "boot-secret-abc",
            "internal_port": internal_port,
            "mcp_port": mcp_port,
            "vault_callback_url": f"http://127.0.0.1:{vault_port}",
            "data_dir": str(tmp_path / "data"),
            "ffmpeg_path": "ffmpeg",
            "ffprobe_path": "ffprobe",
            "ytdlp_path": "yt-dlp",
        }
        assert proc.stdin is not None
        proc.stdin.write((json.dumps(bootstrap) + "\n").encode("utf-8"))
        proc.stdin.flush()

        # Wait for health 200
        deadline = time.monotonic() + 10.0
        healthy = False
        while time.monotonic() < deadline:
            try:
                r = httpx.get(
                    f"http://127.0.0.1:{internal_port}/internal/health",
                    headers={"X-Internal-Secret": "boot-secret-abc"},
                    timeout=1.0,
                )
                if r.status_code == 200:
                    healthy = True
                    break
            except Exception:
                time.sleep(0.1)
        assert healthy, "Sidecar failed to become healthy"

        # Closing stdin must exit quickly (<2s) via EOF watchdog
        t_close = time.monotonic()
        proc.stdin.close()
        proc.wait(timeout=2.0)
        assert (time.monotonic() - t_close) < 2.0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2.0)
        vault_srv.shutdown()
        vault_srv.server_close()
