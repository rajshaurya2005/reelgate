from __future__ import annotations

import json
import socket
import sqlite3
import time
from pathlib import Path

import httpx
import pytest

from tests.conftest import EXPECTED_TOOLS
from tests.integration.harness import RunningSidecar, mcp_rpc, open_ro_sqlite


def _assert_mcp_security_and_tools(
    client: httpx.Client, sidecar: RunningSidecar, token: str
) -> None:
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    hdr = sidecar.mcp_headers

    def post_status(headers: dict[str, str]) -> int:
        return client.post(sidecar.mcp_url, headers=headers, json=payload).status_code

    assert post_status(hdr(token, Host="evil.example:38471")) == 403
    assert post_status(hdr(token, Origin="https://evil.example")) == 403
    no_auth = hdr(token)
    no_auth.pop("Authorization")
    r_missing = client.post(sidecar.mcp_url, headers=no_auth, json=payload)
    assert r_missing.status_code == 401
    assert "bearer" in r_missing.headers.get("www-authenticate", "").lower()
    assert post_status(hdr("wrong-token")) == 401
    assert post_status(hdr(token, **{"MCP-Protocol-Version": "1999-01-01"})) == 400

    r_tools = mcp_rpc(client, sidecar.mcp_url, hdr(token), "tools/list", {})
    assert r_tools.status_code == 200
    tools = r_tools.json()["result"]["tools"]
    assert {t["name"] for t in tools} == EXPECTED_TOOLS
    for tool in tools:
        assert tool.get("outputSchema") is not None
        ann = tool.get("annotations", {})
        for key in ("title", "readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
            assert key in ann


def _assert_ro_db_schema(db_path: Path, account_id: str) -> None:
    assert db_path.exists()
    conn = open_ro_sqlite(db_path)
    try:
        acc_rows = conn.execute(
            "SELECT a.account_id, a.label, a.handle, a.status, a.posting_mode, "
            "a.cooldown_minutes, a.daily_cap, COALESCE(r.daily_count, 0) AS daily_used, "
            "r.cooldown_until, a.style_hint, a.last_login_at, a.last_error, "
            "a.created_at, a.updated_at "
            "FROM accounts_meta a LEFT JOIN rate_limits r ON r.account_id = a.account_id "
            "ORDER BY a.created_at ASC"
        ).fetchall()
        assert len(acc_rows) == 1
        assert acc_rows[0]["account_id"] == account_id
        assert acc_rows[0]["status"] == "ready"
        job_rows = conn.execute(
            "SELECT job_id, account_id, idempotency_key, video_id, canonical_url, "
            "title, caption, cover_timestamp_sec, force_repost, approval_required, "
            "status, progress_pct, warnings_json, local_video_path, local_cover_path, "
            "ig_media_id, ig_permalink, error_code, error_message, created_at, updated_at "
            "FROM jobs"
        ).fetchall()
        assert job_rows == []
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM accounts_meta")
    finally:
        conn.close()


def test_real_sidecar_full_integration_flow(tmp_path: Path) -> None:
    data_dir = tmp_path / "Application Support" / "reelgate"
    initial_token = "e2e-tok-alpha-001"
    rotated_token = "e2e-tok-beta-002"
    sidecar = RunningSidecar(data_dir=data_dir, initial_token=initial_token)
    sidecar.start()

    try:
        assert sidecar.vault.token_fetches == 1
        assert sidecar.vault.unauthorized_hits == 0

        with httpx.Client(timeout=5.0) as client:
            iurl = sidecar.internal_url
            ihdr = sidecar.internal_headers
            assert client.get(f"{iurl}/internal/health").status_code == 401
            bad_hdr = {"X-Internal-Secret": "wrong-secret"}
            assert client.get(f"{iurl}/internal/health", headers=bad_hdr).status_code == 401
            r_health = client.get(f"{iurl}/internal/health", headers=ihdr)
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

            _assert_mcp_security_and_tools(client, sidecar, initial_token)

            r_rotate = client.post(
                f"{iurl}/internal/token", headers=ihdr, json={"mcp_token": rotated_token}
            )
            assert r_rotate.status_code == 200 and r_rotate.json() == {"ok": True}
            murl = sidecar.mcp_url
            assert (
                mcp_rpc(
                    client, murl, sidecar.mcp_headers(initial_token), "tools/list", {}
                ).status_code
                == 401
            )
            assert (
                mcp_rpc(
                    client, murl, sidecar.mcp_headers(rotated_token), "tools/list", {}
                ).status_code
                == 200
            )

            account_id = "acc_01JE2ETESTACCOUNT00001"
            r_acc = client.post(
                f"{iurl}/internal/accounts",
                headers=ihdr,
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
            r_patch = client.patch(
                f"{iurl}/internal/accounts/{account_id}", headers=ihdr, json={"status": "ready"}
            )
            assert r_patch.status_code == 200

            r_list_acc = mcp_rpc(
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

            for bad_url in (
                "http://127.0.0.1:8080/internal/health",
                "file:///etc/passwd",
                "https://169.254.169.254/latest/meta-data/",
                "https://www.youtube.com/playlist?list=PL12345",
                "https://evil.example/watch?v=dQw4w9WgXcQ",
            ):
                r_bad = mcp_rpc(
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

        _assert_ro_db_schema(data_dir / "jobs.db", account_id)
    finally:
        sidecar.stop()


def test_prebound_port_conflict_fails_cleanly(tmp_path: Path) -> None:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    busy_port = int(listener.getsockname()[1])

    sidecar = RunningSidecar(data_dir=tmp_path / "conflict", mcp_port=busy_port)
    try:
        sidecar.start(wait_healthy=False)
        assert sidecar.proc is not None
        rc = sidecar.proc.wait(timeout=10.0)
        assert rc != 0
        assert rc not in (-6, 134)

        with socket.create_connection(("127.0.0.1", busy_port), timeout=1.0) as client_sock:
            conn, _ = listener.accept()
            conn.sendall(b"still-alive")
            conn.close()
            assert client_sock.recv(32) == b"still-alive"
    finally:
        sidecar.stop()
        listener.close()


def test_watchdog_exit_and_restart_orphan_reconciliation(tmp_path: Path) -> None:
    data_dir = tmp_path / "watchdog-data"
    orphan_dir = data_dir / "tmp" / "job_orphan123"
    orphan_dir.mkdir(parents=True, exist_ok=True)
    (orphan_dir / "partial.mp4").write_bytes(b"partial-bytes")

    s1 = RunningSidecar(data_dir=data_dir)
    s1.start()
    try:
        assert s1.proc is not None and s1.proc.stdin is not None
        t0 = time.monotonic()
        s1.proc.stdin.close()
        assert s1.proc.wait(timeout=2.0) == 0
        assert (time.monotonic() - t0) < 2.0
    finally:
        s1.stop()

    orphan_dir.mkdir(parents=True, exist_ok=True)
    (orphan_dir / "partial.mp4").write_bytes(b"partial-bytes-2")
    conn = sqlite3.connect(str(data_dir / "jobs.db"))
    try:
        now = "2026-01-01T12:00:00Z"
        conn.execute(
            "INSERT INTO accounts_meta "
            "(account_id, label, handle, status, posting_mode, cooldown_minutes, daily_cap, "
            "created_at, updated_at) "
            "VALUES ('acc_01CRASH', 'Crash Test', '@crash', 'ready', 'approval_required', "
            "15, 5, ?, ?)",
            (now, now),
        )
        for jid, st in (("job_dl_crash", "downloading"), ("job_tr_crash", "transcoding")):
            conn.execute(
                "INSERT INTO jobs "
                "(job_id, account_id, idempotency_key, request_hash, video_id, canonical_url, "
                "caption, force_repost, approval_required, status, progress_pct, warnings_json, "
                "local_video_path, local_cover_path, created_at, updated_at) "
                "VALUES (?, 'acc_01CRASH', ?, ?, 'dQw4w9WgXcQ', "
                "'https://www.youtube.com/watch?v=dQw4w9WgXcQ', 'cap', 1, 1, ?, 20, '[]', "
                "'/tmp/fake.mp4', '/tmp/fake.jpg', ?, ?)",
                (jid, f"idem-{jid}", f"hash-{jid}", st, now, now),
            )
        conn.commit()
    finally:
        conn.close()

    s2 = RunningSidecar(data_dir=data_dir)
    s2.start()
    try:
        assert not orphan_dir.exists()
        with httpx.Client(timeout=5.0) as client:
            for jid in ("job_dl_crash", "job_tr_crash"):
                r = client.get(
                    f"{s2.internal_url}/internal/jobs/{jid}", headers=s2.internal_headers
                )
                assert r.status_code == 200
                job = r.json()["job"]
                assert job["status"] == "failed"
                assert job["error_code"] == "INTERRUPTED_BY_RESTART"
                assert job["local_video_path"] is None
                assert job["local_cover_path"] is None
    finally:
        s2.stop()
