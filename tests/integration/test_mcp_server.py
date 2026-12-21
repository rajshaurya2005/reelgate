from __future__ import annotations

import json
import time
from unittest.mock import AsyncMock, patch

import httpx

from sidecar.engine.media import VideoMetadata
from sidecar.mcp_server import SERVER_INSTRUCTIONS, create_mcp_asgi_app
from sidecar.orchestrator import Orchestrator
from tests.conftest import EXPECTED_TOOLS


async def test_mcp_tools_list_and_call_schemas(orch: Orchestrator) -> None:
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

    async with app.app.router.lifespan_context(app.app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:38471"
        ) as client:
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
            with patch(
                "sidecar.orchestrator.inspect_video_metadata",
                new=AsyncMock(return_value=fake_meta),
            ):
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

            with patch.object(orch, "_schedule_media_job", return_value=None):
                r_clip = await client.post(
                    "/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 10,
                        "method": "tools/call",
                        "params": {
                            "name": "submit_reel",
                            "arguments": {
                                "account_id": "acc_01JTESTACCOUNT",
                                "youtube_url": "https://youtu.be/dQw4w9WgXcQ",
                                "caption": "Clipped Reel #test",
                                "idempotency_key": "idem-mcp-clip-01",
                                "clip_start_sec": 12.5,
                                "clip_end_sec": 42.5,
                            },
                        },
                    },
                )
            clip_sc = r_clip.json()["result"]["structuredContent"]
            saved_clip = orch.store.get_job(clip_sc["job_id"])
            assert saved_clip is not None
            assert saved_clip["clip_start_sec"] == 12.5
            assert saved_clip["clip_end_sec"] == 42.5

            with patch.object(orch, "_schedule_media_job", return_value=None):
                r_ref = await client.post(
                    "/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 11,
                        "method": "tools/call",
                        "params": {
                            "name": "submit_reel",
                            "arguments": {
                                "account_id": "acc_01JTESTACCOUNT",
                                "youtube_url": "https://youtu.be/dQw4w9WgXcQ",
                                "caption": "Reframed Reel #test",
                                "idempotency_key": "idem-mcp-reframe-1",
                                "clip_start_sec": 0.0,
                                "clip_end_sec": 15.0,
                                "reframe_mode": "blur_pad",
                            },
                        },
                    },
                )
            ref_sc = r_ref.json()["result"]["structuredContent"]
            saved_ref = orch.store.get_job(ref_sc["job_id"])
            assert saved_ref is not None
            assert saved_ref["reframe_mode"] == "blur_pad"
