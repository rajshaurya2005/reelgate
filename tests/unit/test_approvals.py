from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from sidecar.security import SidecarError
from tests.unit.helpers import fake_probe, setup_ig_orchestrator


def _seed_awaiting_job(
    orch: Any,
    *,
    video_id: str = "dQw4w9WgXcQ",
    idem: str = "idem-cover-001",
    status: str = "awaiting_approval",
) -> tuple[dict[str, Any], Path, Path]:
    if orch.store.get_account("acc_01") is None:
        orch.store.create_account(
            account_id="acc_01",
            label="Main",
            handle="@main",
            posting_mode="approval_required",
            cooldown_minutes=15,
            daily_cap=5,
            status="ready",
        )
    job, _ = orch.store.create_or_dedup_job(
        account_id="acc_01",
        idempotency_key=idem,
        video_id=video_id,
        canonical_url=f"https://www.youtube.com/watch?v={video_id}",
        caption="Cover test",
        cover_timestamp_sec=1.0,
        force_repost=False,
        approval_required=True,
    )
    job_dir = orch.workspace.create_job_dir(job["job_id"])
    reel = job_dir / "reel.mp4"
    reel.write_bytes(b"reel-bytes")
    cover = job_dir / "cover.jpg"
    cover.write_bytes(b"old-cover")
    updated = orch.store.update_job(
        job["job_id"],
        status=status,
        local_video_path=str(reel),
        local_cover_path=str(cover),
    )
    assert updated is not None
    return updated, reel, cover


def _audit_events(orch: Any, job_id: str, event_type: str) -> list[dict[str, Any]]:
    with orch.store._lock:
        rows = orch.store._conn.execute(
            "SELECT actor, details_json FROM audit_log WHERE job_id = ? AND event_type = ?",
            (job_id, event_type),
        ).fetchall()
    return [{"actor": r["actor"], "details": json.loads(r["details_json"])} for r in rows]


async def test_update_job_cover_atomic_replace_event_and_audit(tmp_path: Path) -> None:
    orch, _ = setup_ig_orchestrator(tmp_path)
    job, _reel, cover = _seed_awaiting_job(orch)
    queue = orch.events.subscribe()
    captured: dict[str, Any] = {}

    async def fake_extract(
        _video_path: Path,
        out_path: Path,
        _ffmpeg: str,
        *,
        timestamp_sec: float | None = None,
        duration_sec: float = 0.0,
        **_kw: Any,
    ) -> Path:
        captured["out_path"] = out_path
        captured["timestamp_sec"] = timestamp_sec
        captured["duration_sec"] = duration_sec
        out_path.write_bytes(b"new-cover-jpeg")
        return out_path

    with (
        patch("sidecar.orchestrator.probe_media", new=AsyncMock(return_value=fake_probe())),
        patch("sidecar.orchestrator.extract_cover", side_effect=fake_extract),
    ):
        updated = await orch.update_job_cover(job["job_id"], 5.25)

    assert captured["out_path"].name == "cover.tmp.jpg"
    assert captured["timestamp_sec"] == 5.25
    assert captured["duration_sec"] == 20.0
    assert not captured["out_path"].exists()
    assert cover.read_bytes() == b"new-cover-jpeg"
    assert updated["cover_timestamp_sec"] == 5.25
    assert updated["local_cover_path"] == str(cover)

    audits = _audit_events(orch, job["job_id"], "job_cover_updated")
    assert audits == [{"actor": "user", "details": {"cover_timestamp_sec": 5.25}}]

    event_name, payload = queue.get_nowait()
    assert event_name == "job:updated"
    assert payload["job"]["cover_timestamp_sec"] == 5.25
    orch.events.unsubscribe(queue)
    orch.store.close()


async def test_update_job_cover_clamps_timestamp_to_duration(tmp_path: Path) -> None:
    orch, _ = setup_ig_orchestrator(tmp_path)
    job, _reel, _cover = _seed_awaiting_job(orch)

    async def fake_extract(_vid: Path, out: Path, *_a: Any, **_kw: Any) -> Path:
        out.write_bytes(b"clamped")
        return out

    with (
        patch("sidecar.orchestrator.probe_media", new=AsyncMock(return_value=fake_probe())),
        patch("sidecar.orchestrator.extract_cover", side_effect=fake_extract),
    ):
        updated = await orch.update_job_cover(job["job_id"], 99.0)

    assert updated["cover_timestamp_sec"] == 19.9
    orch.store.close()


async def test_update_job_cover_failure_preserves_existing_cover(tmp_path: Path) -> None:
    orch, _ = setup_ig_orchestrator(tmp_path)
    job, _reel, cover = _seed_awaiting_job(orch)

    async def empty_extract(_vid: Path, out: Path, *_a: Any, **_kw: Any) -> Path:
        out.write_bytes(b"")
        return out

    with (
        patch("sidecar.orchestrator.probe_media", new=AsyncMock(return_value=fake_probe())),
        patch("sidecar.orchestrator.extract_cover", side_effect=empty_extract),
        pytest.raises(SidecarError) as exc,
    ):
        await orch.update_job_cover(job["job_id"], 2.0)

    assert exc.value.code == "MEDIA_UNSUPPORTED"
    assert cover.read_bytes() == b"old-cover"
    assert not (cover.parent / "cover.tmp.jpg").exists()
    assert _audit_events(orch, job["job_id"], "job_cover_updated") == []
    orch.store.close()


@pytest.mark.parametrize(
    "bad_ts",
    [-0.1, float("nan"), float("inf"), float("-inf"), True, False, "2.5", None],
)
async def test_update_job_cover_rejects_invalid_timestamps(tmp_path: Path, bad_ts: Any) -> None:
    orch, _ = setup_ig_orchestrator(tmp_path)
    job, _reel, _cover = _seed_awaiting_job(orch)

    with pytest.raises(SidecarError) as exc:
        await orch.update_job_cover(job["job_id"], bad_ts)
    assert exc.value.code == "INVALID_REQUEST"
    assert exc.value.http_status == 400
    orch.store.close()


async def test_update_job_cover_guards_state_missing_and_path_root(tmp_path: Path) -> None:
    orch, _ = setup_ig_orchestrator(tmp_path)

    with pytest.raises(SidecarError) as exc_missing:
        await orch.update_job_cover("job_01MISSING", 1.0)
    assert exc_missing.value.code == "JOB_NOT_FOUND"
    assert exc_missing.value.http_status == 404

    queued, _reel, _cover = _seed_awaiting_job(
        orch, video_id="AAAAAAAAAAA", idem="idem-cover-002", status="queued"
    )
    with pytest.raises(SidecarError) as exc_state:
        await orch.update_job_cover(queued["job_id"], 1.0)
    assert exc_state.value.code == "INVALID_STATE"
    assert exc_state.value.http_status == 409

    escaped_job, _reel2, _cover2 = _seed_awaiting_job(
        orch, video_id="BBBBBBBBBBB", idem="idem-cover-003", status="awaiting_approval"
    )
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"nope")
    orch.store.update_job(escaped_job["job_id"], local_video_path=str(outside))
    with pytest.raises(SidecarError) as exc_path:
        await orch.update_job_cover(escaped_job["job_id"], 1.0)
    assert exc_path.value.code == "INVALID_PATH"
    assert exc_path.value.http_status == 400

    missing_vid_job, reel3, _cover3 = _seed_awaiting_job(
        orch, video_id="CCCCCCCCCCC", idem="idem-cover-004", status="awaiting_approval"
    )
    reel3.unlink()
    with pytest.raises(SidecarError) as exc_vid:
        await orch.update_job_cover(missing_vid_job["job_id"], 1.0)
    assert exc_vid.value.code == "MEDIA_UNSUPPORTED"
    orch.store.close()


async def test_update_job_cover_aborts_if_state_changes_mid_extract(tmp_path: Path) -> None:
    orch, _ = setup_ig_orchestrator(tmp_path)
    job, _reel, cover = _seed_awaiting_job(orch)

    async def racing_extract(_vid: Path, out: Path, *_a: Any, **_kw: Any) -> Path:
        orch.store.update_job(job["job_id"], status="rejected")
        out.write_bytes(b"stale-new-cover")
        return out

    with (
        patch("sidecar.orchestrator.probe_media", new=AsyncMock(return_value=fake_probe())),
        patch("sidecar.orchestrator.extract_cover", side_effect=racing_extract),
        pytest.raises(SidecarError) as exc,
    ):
        await orch.update_job_cover(job["job_id"], 3.0)

    assert exc.value.code == "INVALID_STATE"
    assert exc.value.http_status == 409
    assert cover.read_bytes() == b"old-cover"
    assert not (cover.parent / "cover.tmp.jpg").exists()
    orch.store.close()


async def test_update_job_cover_serializes_concurrent_calls(tmp_path: Path) -> None:
    orch, _ = setup_ig_orchestrator(tmp_path)
    job, _reel, cover = _seed_awaiting_job(orch)
    active = 0
    max_active = 0

    async def slow_extract(
        _vid: Path,
        out: Path,
        *_a: Any,
        timestamp_sec: float | None = None,
        **_kw: Any,
    ) -> Path:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        try:
            await asyncio.sleep(0.04)
            out.write_bytes(f"frame-{timestamp_sec}".encode())
            return out
        finally:
            active -= 1

    with (
        patch("sidecar.orchestrator.probe_media", new=AsyncMock(return_value=fake_probe())),
        patch("sidecar.orchestrator.extract_cover", side_effect=slow_extract),
    ):
        r1, r2 = await asyncio.gather(
            orch.update_job_cover(job["job_id"], 2.0),
            orch.update_job_cover(job["job_id"], 7.5),
        )

    assert max_active == 1
    assert {r1["cover_timestamp_sec"], r2["cover_timestamp_sec"]} == {2.0, 7.5}
    assert not (cover.parent / "cover.tmp.jpg").exists()
    final_job = orch.store.get_job(job["job_id"])
    assert final_job is not None
    assert cover.read_bytes() == f"frame-{final_job['cover_timestamp_sec']}".encode()
    assert len(_audit_events(orch, job["job_id"], "job_cover_updated")) == 2
    orch.store.close()
