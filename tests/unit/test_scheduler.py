from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from sidecar.core.scheduler import (
    JobScheduler,
    approve_job_workflow,
    process_due_scheduled_jobs,
    validate_scheduled_for,
)
from sidecar.db.models import format_iso
from sidecar.engine.media import ProbeResult
from sidecar.security import SidecarError, utc_now
from tests.unit.helpers import fake_probe, setup_ig_orchestrator


def test_validate_scheduled_for_rules() -> None:
    assert validate_scheduled_for(None) is None
    future = utc_now() + timedelta(hours=2)
    assert validate_scheduled_for(format_iso(future)) == format_iso(future)
    offset_str = future.isoformat().replace("+00:00", "+00:00")
    assert validate_scheduled_for(offset_str) == format_iso(future)

    for bad in (
        "",
        "   ",
        12345,
        "not-a-date",
        "2026-12-31T12:00:00",
        format_iso(utc_now() - timedelta(minutes=1)),
        format_iso(utc_now() + timedelta(days=31)),
    ):
        with pytest.raises(SidecarError) as exc:
            validate_scheduled_for(bad)
        assert exc.value.code == "INVALID_REQUEST"


async def test_submit_bypasses_rate_limit_and_auto_post_parks_scheduled(tmp_path: Path) -> None:
    orch, _state = setup_ig_orchestrator(tmp_path)
    orch.store.create_account(
        account_id="acc_01",
        label="Main",
        handle="@main",
        posting_mode="auto_post",
        cooldown_minutes=60,
        daily_cap=1,
        status="ready",
    )
    orch.store.record_upload_success("acc_01", 60)
    future_iso = format_iso(utc_now() + timedelta(days=2))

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
        patch.object(orch, "_schedule_upload_job") as mock_upload,
    ):
        res = await orch.submit_reel(
            account_id="acc_01",
            youtube_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            caption="Scheduled Reel",
            idempotency_key="idem-sched-auto-1",
            scheduled_for=future_iso,
        )
        job_id = res["job_id"]
        await orch._tasks[job_id]

        job = orch.store.get_job(job_id)
        assert job is not None
        assert job["status"] == "scheduled"
        assert job["progress_pct"] == 70
        assert job["scheduled_for"] == future_iso
        assert job["local_video_path"] is not None
        assert Path(job["local_video_path"]).exists()
        assert mock_upload.call_count == 0
        assert job_id in orch.store.list_active_job_ids()
        assert orch.store.count_active_jobs() == 0

        old_ts = 1000.0
        job_dir = orch.workspace.job_dir(job_id)
        os.utime(job_dir, (old_ts, old_ts))
        removed = orch.workspace.sweep_orphans(
            orch.store.list_active_job_ids(), max_age_sec=86400.0
        )
        assert job_id not in removed
        assert job_dir.exists()

        reconciled = orch.store.reconcile_interrupted_jobs()
        assert all(r["job_id"] != job_id for r in reconciled)
        still_sched = orch.store.get_job(job_id)
        assert still_sched is not None and still_sched["status"] == "scheduled"

        cancelled = await orch.cancel_job(job_id, actor="user")
        assert cancelled["status"] == "cancelled"
        assert not job_dir.exists()

    orch.store.close()


async def test_scheduler_dispatch_defer_and_disabled_account(tmp_path: Path) -> None:
    orch, _state = setup_ig_orchestrator(tmp_path)
    orch.store.create_account(
        account_id="acc_due",
        label="Due",
        handle="@due",
        posting_mode="auto_post",
        cooldown_minutes=0,
        daily_cap=5,
        status="ready",
    )
    orch.store.create_account(
        account_id="acc_dis",
        label="Disabled",
        handle="@dis",
        posting_mode="auto_post",
        cooldown_minutes=0,
        daily_cap=5,
        status="disabled",
    )

    now = utc_now()
    due_iso = format_iso(now - timedelta(seconds=5))
    future_iso = format_iso(now + timedelta(hours=3))

    def _seed_scheduled(acc_id: str, vid: str, key: str, ts: str) -> str:
        job, _ = orch.store.create_or_dedup_job(
            account_id=acc_id,
            idempotency_key=key,
            video_id=vid,
            canonical_url=f"https://www.youtube.com/watch?v={vid}",
            caption="Sched",
            cover_timestamp_sec=None,
            force_repost=False,
            approval_required=False,
            scheduled_for=ts,
        )
        d = orch.workspace.create_job_dir(job["job_id"])
        (d / "reel.mp4").write_bytes(b"mp4")
        orch.store.update_job(
            job["job_id"],
            status="scheduled",
            progress_pct=70,
            local_video_path=str(d / "reel.mp4"),
        )
        return job["job_id"]

    j_due = _seed_scheduled("acc_due", "11111111111", "idem-sched-due-01", due_iso)
    j_due2 = _seed_scheduled(
        "acc_due", "44444444444", "idem-sched-due-02", format_iso(now - timedelta(seconds=1))
    )
    j_wait = _seed_scheduled("acc_due", "22222222222", "idem-sched-wait-1", future_iso)
    j_dis = _seed_scheduled("acc_dis", "33333333333", "idem-sched-dis-01", due_iso)
    orch.store.create_account(
        account_id="acc_auth",
        label="Auth",
        handle="@auth",
        posting_mode="auto_post",
        cooldown_minutes=0,
        daily_cap=5,
        status="needs_auth",
    )
    j_auth = _seed_scheduled("acc_auth", "55555555555", "idem-sched-auth-1", due_iso)

    dispatched: list[str] = []

    orch.store.record_upload_success("acc_due", 15)
    count_rl = await process_due_scheduled_jobs(
        store=orch.store,
        workspace=orch.workspace,
        events=orch.events,
        schedule_upload_fn=dispatched.append,
        now_iso=format_iso(now),
    )
    assert count_rl == 0
    due_still = orch.store.get_job(j_due)
    assert due_still is not None and due_still["status"] == "scheduled"
    dis_job = orch.store.get_job(j_dis)
    assert dis_job is not None and dis_job["status"] == "failed"
    assert dis_job["error_code"] == "ACCOUNT_NOT_READY"
    assert not orch.workspace.job_dir(j_dis).exists()

    with orch.store._lock:
        orch.store._conn.execute(
            "UPDATE rate_limits SET cooldown_until = NULL WHERE account_id = 'acc_due'"
        )
    count_ok = await process_due_scheduled_jobs(
        store=orch.store,
        workspace=orch.workspace,
        events=orch.events,
        schedule_upload_fn=dispatched.append,
        now_iso=format_iso(now),
    )
    assert count_ok == 1
    assert dispatched == [j_due]
    due_after = orch.store.get_job(j_due)
    due2_after = orch.store.get_job(j_due2)
    wait_after = orch.store.get_job(j_wait)
    auth_after = orch.store.get_job(j_auth)
    assert due_after is not None and due_after["status"] == "queued"
    assert due2_after is not None and due2_after["status"] == "scheduled"
    assert wait_after is not None and wait_after["status"] == "scheduled"
    assert auth_after is not None and auth_after["status"] == "scheduled"

    scheduler = JobScheduler(
        store=orch.store,
        workspace=orch.workspace,
        events=orch.events,
        schedule_upload_fn=lambda _id: None,
        poll_interval_sec=0.05,
    )
    scheduler.start()
    await scheduler.stop()
    orch.store.close()


async def test_approve_job_workflow_schedule_inherit_and_clear(tmp_path: Path) -> None:
    orch, _state = setup_ig_orchestrator(tmp_path)
    orch.store.create_account(
        account_id="acc_01",
        label="Main",
        handle="@main",
        posting_mode="approval_required",
        cooldown_minutes=0,
        daily_cap=5,
        status="ready",
    )
    future_iso = format_iso(utc_now() + timedelta(days=1))
    j1, _ = orch.store.create_or_dedup_job(
        account_id="acc_01",
        idempotency_key="idem-app-sched-01",
        video_id="aaaaaaaaaaa",
        canonical_url="https://www.youtube.com/watch?v=aaaaaaaaaaa",
        caption="Init",
        cover_timestamp_sec=None,
        force_repost=False,
        approval_required=True,
        scheduled_for=future_iso,
    )
    orch.store.update_job(j1["job_id"], status="awaiting_approval")
    mock_up = AsyncMock()
    updated = await approve_job_workflow(
        j1["job_id"],
        store=orch.store,
        events=orch.events,
        schedule_upload_fn=mock_up,
    )
    assert updated["status"] == "scheduled"
    assert updated["scheduled_for"] == future_iso
    assert mock_up.call_count == 0

    j2, _ = orch.store.create_or_dedup_job(
        account_id="acc_01",
        idempotency_key="idem-app-clear-01",
        video_id="bbbbbbbbbbb",
        canonical_url="https://www.youtube.com/watch?v=bbbbbbbbbbb",
        caption="Init",
        cover_timestamp_sec=None,
        force_repost=False,
        approval_required=True,
        scheduled_for=future_iso,
    )
    orch.store.update_job(j2["job_id"], status="awaiting_approval")
    dispatched: list[str] = []
    updated2 = await approve_job_workflow(
        j2["job_id"],
        scheduled_for="",
        store=orch.store,
        events=orch.events,
        schedule_upload_fn=dispatched.append,
    )
    assert updated2["status"] == "queued"
    assert dispatched == [j2["job_id"]]
    orch.store.close()
