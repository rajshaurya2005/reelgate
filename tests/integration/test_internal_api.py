from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx

from sidecar.db.models import format_iso
from sidecar.internal_api import create_internal_app
from sidecar.orchestrator import Orchestrator
from sidecar.security import utc_now
from tests.unit.helpers import fake_probe


async def test_internal_api_endpoints_and_auth(orch: Orchestrator) -> None:
    app = create_internal_app(orch)
    headers = {"X-Internal-Secret": "internal-test-secret"}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:51420") as client:
        assert (await client.get("/internal/health")).status_code == 401

        r = await client.get("/internal/health", headers=headers)
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

        r_tok = await client.post("/internal/token", headers=headers, json={"mcp_token": "new-tok"})
        assert r_tok.status_code == 200
        assert orch.verify_mcp_token("new-tok") is True
        assert orch.verify_mcp_token("mcp-test-token") is False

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
        listed = (await client.get("/internal/accounts", headers=headers)).json()["accounts"]
        assert listed[0]["account_id"] == "acc_01JINT"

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


async def test_internal_api_update_job_cover(orch: Orchestrator) -> None:
    orch.store.create_account(
        account_id="acc_01JCOV",
        label="Cover Test",
        handle="@cov_test",
        posting_mode="approval_required",
        cooldown_minutes=15,
        daily_cap=5,
        status="ready",
    )
    job, _ = orch.store.create_or_dedup_job(
        account_id="acc_01JCOV",
        idempotency_key="idem-int-cover-01",
        video_id="dQw4w9WgXcQ",
        canonical_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        caption="Cover API test",
        cover_timestamp_sec=0.5,
        force_repost=False,
        approval_required=True,
    )
    job_dir = orch.workspace.create_job_dir(job["job_id"])
    reel = job_dir / "reel.mp4"
    reel.write_bytes(b"video")
    cover = job_dir / "cover.jpg"
    cover.write_bytes(b"old")
    orch.store.update_job(
        job["job_id"],
        status="awaiting_approval",
        local_video_path=str(reel),
        local_cover_path=str(cover),
    )

    app = create_internal_app(orch)
    headers = {"X-Internal-Secret": "internal-test-secret"}
    route = f"/internal/jobs/{job['job_id']}/cover"

    async def fake_extract(_vid: Path, out: Path, *_a: Any, **_kw: Any) -> Path:
        out.write_bytes(b"updated-jpg")
        return out

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:51420") as client:
        assert (await client.post(route, json={"timestamp_sec": 2.0})).status_code == 401
        assert (await client.post(route, headers=headers)).status_code == 400
        assert (
            await client.post(route, headers=headers, json={"timestamp_sec": -1})
        ).status_code == 400

        with (
            patch("sidecar.orchestrator.probe_media", new=AsyncMock(return_value=fake_probe())),
            patch("sidecar.orchestrator.extract_cover", side_effect=fake_extract),
        ):
            r_ok = await client.post(route, headers=headers, json={"timestamp_sec": 4.25})
        assert r_ok.status_code == 200
        body = r_ok.json()
        assert body["job"]["cover_timestamp_sec"] == 4.25
        assert body["job"]["local_cover_path"] == str(cover)
        assert cover.read_bytes() == b"updated-jpg"

        orch.store.update_job(job["job_id"], status="queued")
        r_conflict = await client.post(route, headers=headers, json={"timestamp_sec": 3.0})
        assert r_conflict.status_code == 409
        assert r_conflict.json()["error"]["code"] == "INVALID_STATE"

        r_missing = await client.post(
            "/internal/jobs/job_01NOTFOUND/cover",
            headers=headers,
            json={"timestamp_sec": 1.0},
        )
        assert r_missing.status_code == 404


async def test_internal_api_cover_and_scheduled_approve_preserve_each_other(
    orch: Orchestrator,
) -> None:
    orch.store.create_account(
        account_id="acc_01JMIX",
        label="Combined Test",
        handle="@mix_test",
        posting_mode="approval_required",
        cooldown_minutes=15,
        daily_cap=5,
        status="ready",
    )
    initial_sched = format_iso(utc_now() + timedelta(hours=3))
    updated_sched = format_iso(utc_now() + timedelta(hours=5))
    job, _ = orch.store.create_or_dedup_job(
        account_id="acc_01JMIX",
        idempotency_key="idem-int-mix-01",
        video_id="dQw4w9WgXcQ",
        canonical_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        caption="Combined test",
        cover_timestamp_sec=0.5,
        clip_start_sec=10.0,
        clip_end_sec=40.0,
        reframe_mode="center_crop",
        scheduled_for=initial_sched,
        force_repost=False,
        approval_required=True,
    )
    job_dir = orch.workspace.create_job_dir(job["job_id"])
    reel = job_dir / "reel.mp4"
    reel.write_bytes(b"video")
    cover = job_dir / "cover.jpg"
    cover.write_bytes(b"old")
    orch.store.update_job(
        job["job_id"],
        status="awaiting_approval",
        local_video_path=str(reel),
        local_cover_path=str(cover),
    )

    app = create_internal_app(orch)
    headers = {"X-Internal-Secret": "internal-test-secret"}

    async def fake_extract(_vid: Path, out: Path, *_a: Any, **_kw: Any) -> Path:
        out.write_bytes(b"new-cover")
        return out

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:51420") as client:
        with (
            patch("sidecar.orchestrator.probe_media", new=AsyncMock(return_value=fake_probe())),
            patch("sidecar.orchestrator.extract_cover", side_effect=fake_extract),
        ):
            r_cov = await client.post(
                f"/internal/jobs/{job['job_id']}/cover",
                headers=headers,
                json={"timestamp_sec": 7.5},
            )
        assert r_cov.status_code == 200
        cov_job = r_cov.json()["job"]
        assert cov_job["cover_timestamp_sec"] == 7.5
        assert cov_job["scheduled_for"] == initial_sched
        assert cov_job["clip_start_sec"] == 10.0
        assert cov_job["clip_end_sec"] == 40.0
        assert cov_job["reframe_mode"] == "center_crop"

        r_app = await client.post(
            f"/internal/jobs/{job['job_id']}/approve",
            headers=headers,
            json={"caption": "Edited caption", "scheduled_for": updated_sched},
        )
        assert r_app.status_code == 200
        sched_job = r_app.json()["job"]
        assert sched_job["status"] == "scheduled"
        assert sched_job["scheduled_for"] == updated_sched
        assert sched_job["cover_timestamp_sec"] == 7.5
        assert sched_job["local_cover_path"] == str(cover)
        assert sched_job["caption"] == "Edited caption"
