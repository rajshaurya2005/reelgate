from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from sidecar.engine.media import ProbeResult
from sidecar.security import SidecarError
from tests.unit.helpers import fake_probe, setup_ig_orchestrator


async def _wait_for_status(orch: Any, job_id: str, target: str, tries: int = 50) -> dict[str, Any]:
    for _ in range(tries):
        job = orch.store.get_job(job_id)
        if job and job["status"] == target:
            return job
        await asyncio.sleep(0.02)
    job = orch.store.get_job(job_id)
    assert job is not None
    return job


async def test_approval_required_flow_and_cleanup(tmp_path: Path) -> None:
    orch, state = setup_ig_orchestrator(tmp_path)
    orch.store.create_account(
        account_id="acc_01",
        label="Main",
        handle="@main",
        posting_mode="approval_required",
        cooldown_minutes=15,
        daily_cap=5,
        status="ready",
    )

    async def fake_download(_url: str, dest: Path, *_a: Any, **_kw: Any) -> Path:
        src = dest / "source.mp4"
        src.write_bytes(b"video")
        return src

    async def fake_prepare(
        _src: Path, dest: Path, *_a: Any, **_kw: Any
    ) -> tuple[Path, ProbeResult]:
        reel = dest / "reel.mp4"
        reel.write_bytes(b"reel")
        return reel, fake_probe()

    async def fake_cover(_vid: Path, cover: Path, *_a: Any, **_kw: Any) -> Path:
        cover.write_bytes(b"jpg")
        return cover

    with (
        patch("sidecar.orchestrator.download_video", side_effect=fake_download),
        patch("sidecar.orchestrator.prepare_reel_media", side_effect=fake_prepare),
        patch("sidecar.orchestrator.extract_cover", side_effect=fake_cover),
    ):
        res = await orch.submit_reel(
            account_id="acc_01",
            youtube_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            caption="Initial #reel",
            idempotency_key="idem-approve-001",
        )
        job_id = res["job_id"]
        assert res["approval_required"] is True

        job = await _wait_for_status(orch, job_id, "awaiting_approval")
        assert job["status"] == "awaiting_approval"
        assert job["local_video_path"] is not None
        assert Path(job["local_video_path"]).exists()
        assert state["uploaded"] == []

        await orch.approve_job(job_id, caption="Edited #reel")
        job = await _wait_for_status(orch, job_id, "succeeded")
        assert job["status"] == "succeeded"
        assert job["ig_media_id"] == "media_1"
        assert state["uploaded"][0][1] == "Edited #reel"
        assert not orch.workspace.job_dir(job_id).exists()

        with pytest.raises(SidecarError) as exc:
            await orch.submit_reel(
                account_id="acc_01",
                youtube_url="https://www.youtube.com/watch?v=AAAAAAAAAAA",
                caption="Second #reel",
                idempotency_key="idem-cooldown-01",
            )
        assert exc.value.code == "RATE_LIMITED"
        assert exc.value.retry_after_sec is not None and exc.value.retry_after_sec > 0

        with pytest.raises(SidecarError) as exc:
            await orch.cancel_job(job_id)
        assert exc.value.code == "JOB_NOT_CANCELLABLE"

    orch.store.close()


async def test_serial_per_account_lock_and_parallel_temp_dirs(tmp_path: Path) -> None:
    orch, state = setup_ig_orchestrator(tmp_path)
    state["upload_sleep"] = 0.08
    orch.store.create_account(
        account_id="acc_01",
        label="Main",
        handle="@main",
        posting_mode="auto_post",
        cooldown_minutes=0,
        daily_cap=10,
        status="ready",
    )
    created_dirs: list[Path] = []

    async def fake_download(_url: str, dest: Path, *_a: Any, **_kw: Any) -> Path:
        created_dirs.append(dest)
        await asyncio.sleep(0.02)
        src = dest / "source.mp4"
        src.write_bytes(b"video")
        return src

    async def fake_prepare(
        _src: Path, dest: Path, *_a: Any, **_kw: Any
    ) -> tuple[Path, ProbeResult]:
        reel = dest / "reel.mp4"
        reel.write_bytes(b"reel")
        return reel, fake_probe()

    async def fake_cover(_vid: Path, cover: Path, *_a: Any, **_kw: Any) -> Path:
        cover.write_bytes(b"jpg")
        return cover

    with (
        patch("sidecar.orchestrator.download_video", side_effect=fake_download),
        patch("sidecar.orchestrator.prepare_reel_media", side_effect=fake_prepare),
        patch("sidecar.orchestrator.extract_cover", side_effect=fake_cover),
    ):
        r1 = await orch.submit_reel(
            account_id="acc_01",
            youtube_url="https://www.youtube.com/watch?v=11111111111",
            caption="First",
            idempotency_key="idem-serial-0001",
        )
        r2 = await orch.submit_reel(
            account_id="acc_01",
            youtube_url="https://www.youtube.com/watch?v=22222222222",
            caption="Second",
            idempotency_key="idem-serial-0002",
        )
        for _ in range(100):
            j1 = orch.store.get_job(r1["job_id"])
            j2 = orch.store.get_job(r2["job_id"])
            if j1 and j2 and j1["status"] == "succeeded" and j2["status"] == "succeeded":
                break
            await asyncio.sleep(0.03)

    assert len(set(created_dirs)) == 2
    assert state["max_concurrent_uploads"] == 1
    assert not orch.workspace.job_dir(r1["job_id"]).exists()
    assert not orch.workspace.job_dir(r2["job_id"]).exists()
    orch.store.close()


async def test_circuit_breaker_rate_limit_and_2fa_challenge_resume(tmp_path: Path) -> None:
    orch, state = setup_ig_orchestrator(tmp_path)
    state["raise_rate_limit"] = True
    orch.store.create_account(
        account_id="acc_01",
        label="Main",
        handle="@main",
        posting_mode="auto_post",
        cooldown_minutes=0,
        daily_cap=5,
        status="ready",
    )
    job, _ = orch.store.create_or_dedup_job(
        account_id="acc_01",
        idempotency_key="idem-rl-00001",
        video_id="aaaaaaaaaaa",
        canonical_url="https://www.youtube.com/watch?v=aaaaaaaaaaa",
        caption="Rate limited",
        cover_timestamp_sec=None,
        force_repost=False,
        approval_required=False,
    )
    job_dir = orch.workspace.create_job_dir(job["job_id"])
    reel = job_dir / "reel.mp4"
    reel.write_bytes(b"reel")
    orch.store.update_job(job["job_id"], local_video_path=str(reel))
    await orch._run_upload(job["job_id"])
    updated_job = orch.store.get_job(job["job_id"])
    updated_acc = orch.store.get_account("acc_01")
    assert updated_job is not None and updated_job["error_code"] == "RATE_LIMITED"
    assert updated_acc is not None and updated_acc["status"] == "rate_limited"
    assert updated_acc["cooldown_until"] is not None

    state["raise_rate_limit"] = False
    state["raise_2fa_on_upload"] = True
    orch.store.update_account("acc_01", status="ready")
    job2, _ = orch.store.create_or_dedup_job(
        account_id="acc_01",
        idempotency_key="idem-2fa-0001",
        video_id="bbbbbbbbbbb",
        canonical_url="https://www.youtube.com/watch?v=bbbbbbbbbbb",
        caption="Needs 2FA",
        cover_timestamp_sec=None,
        force_repost=False,
        approval_required=False,
    )
    job2_dir = orch.workspace.create_job_dir(job2["job_id"])
    reel2 = job2_dir / "reel.mp4"
    reel2.write_bytes(b"reel2")
    orch.store.update_job(job2["job_id"], local_video_path=str(reel2))
    await orch._run_upload(job2["job_id"])
    paused = orch.store.get_job(job2["job_id"])
    assert paused is not None
    assert paused["status"] == "awaiting_approval"
    assert paused["error_code"] == "IG_CHALLENGE_REQUIRED"
    assert reel2.exists()

    res = await orch.resolve_challenge("acc_01", code="123456")
    assert res.ok is True and res.status == "ready"
    final_job = await _wait_for_status(orch, job2["job_id"], "succeeded")
    assert final_job["status"] == "succeeded"
    assert not reel2.exists()

    job3, _ = orch.store.create_or_dedup_job(
        account_id="acc_01",
        idempotency_key="idem-crash-01",
        video_id="ccccccccccc",
        canonical_url="https://www.youtube.com/watch?v=ccccccccccc",
        caption="Crashed",
        cover_timestamp_sec=None,
        force_repost=False,
        approval_required=True,
    )
    orch.store.update_job(job3["job_id"], status="transcoding")
    with patch("sidecar.orchestrator.get_binary_version", new=AsyncMock(return_value="1.0")):
        await orch.startup()
    crashed = orch.store.get_job(job3["job_id"])
    assert crashed is not None
    assert crashed["status"] == "failed"
    assert crashed["error_code"] == "INTERRUPTED_BY_RESTART"
    orch.store.close()
