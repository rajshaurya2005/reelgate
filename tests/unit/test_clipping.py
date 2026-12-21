from __future__ import annotations

import math
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest

from sidecar.core.submission import validate_clip_bounds
from sidecar.db.store import JobStore, compute_request_hash
from sidecar.engine.media import (
    build_download_sections_args,
    build_ffmpeg_transcode_args,
    build_trim_args,
    compute_clip_download_window,
    needs_transcode,
    parse_ffprobe_output,
)
from sidecar.engine.media_models import ProbeResult
from sidecar.security import SidecarError
from tests.unit.helpers import setup_ig_orchestrator


def test_validate_clip_bounds_valid_and_normalization() -> None:
    assert validate_clip_bounds(None, None) == (None, None)
    assert validate_clip_bounds(None, 30) == (0.0, 30.0)
    assert validate_clip_bounds(15.5, 45.5) == (15.5, 45.5)
    assert validate_clip_bounds(0, 3.0) == (0.0, 3.0)
    assert validate_clip_bounds(10, 190) == (10.0, 190.0)


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (10.0, None),
        (10.0, 10.0),
        (20.0, 10.0),
        (-1.0, 15.0),
        (0.0, 2.9),
        (10.0, 191.0),
        (math.nan, 30.0),
        (0.0, math.inf),
        (True, 30.0),
        ("10", 30.0),
        (0.0, False),
    ],
)
def test_validate_clip_bounds_rejects_invalid(start: object, end: object) -> None:
    with pytest.raises(SidecarError) as exc:
        validate_clip_bounds(start, end)
    assert exc.value.code == "INVALID_REQUEST"


def test_download_sections_and_trim_args() -> None:
    assert build_download_sections_args(None, None) == []
    assert build_trim_args(None, None) == ([], [])

    assert compute_clip_download_window(1.0, 20.0) == (0.0, 22.0, 0.0)
    assert build_download_sections_args(1.0, 20.0) == ["--download-sections", "*0.000-22.000"]

    assert compute_clip_download_window(15.0, 45.0) == (13.0, 47.0, 13.0)
    assert build_download_sections_args(15.0, 45.0) == ["--download-sections", "*13.000-47.000"]

    trim_in, trim_out = build_trim_args(15.0, 45.0, 13.0)
    assert trim_in == ["-ss", "2.000"]
    assert trim_out == ["-t", "30.000"]

    probe = ProbeResult(
        duration_sec=600.0,
        width=1080,
        height=1920,
        video_codec="h264",
        pix_fmt="yuv420p",
        video_profile="high",
        has_audio=True,
        audio_codec="aac",
        audio_sample_rate=48000,
        size_bytes=5_000_000,
        container_ext=".mp4",
    )
    assert needs_transcode(probe) is False
    assert needs_transcode(probe, clip_start_sec=15.0, clip_end_sec=45.0) is True

    args = build_ffmpeg_transcode_args(
        Path("/tmp/source.mp4"),
        Path("/tmp/reel.mp4"),
        probe,
        "/usr/bin/ffmpeg",
        clip_start_sec=15.0,
        clip_end_sec=45.0,
        download_offset_sec=13.0,
    )
    ss_idx = args.index("-ss")
    i_idx = args.index("-i")
    t_idx = args.index("-t")
    mf_idx = args.index("-movflags")
    assert ss_idx < i_idx
    assert args[ss_idx + 1] == "2.000"
    assert i_idx < t_idx < mf_idx
    assert args[t_idx + 1] == "30.000"


def test_parse_ffprobe_skip_duration_check(tmp_path: Path) -> None:
    src = tmp_path / "long.mp4"
    src.write_bytes(b"fake")
    raw = (
        '{"format":{"duration":"600.0","size":"1000"},'
        '"streams":[{"codec_type":"video","codec_name":"h264","pix_fmt":"yuv420p",'
        '"width":1080,"height":1920}]}'
    )
    with pytest.raises(SidecarError) as exc:
        parse_ffprobe_output(raw, src)
    assert exc.value.code == "MEDIA_UNSUPPORTED"

    probe = parse_ffprobe_output(raw, src, skip_duration_check=True)
    assert probe.duration_sec == 600.0


async def test_clip_aware_dedup_and_request_hash(tmp_path: Path) -> None:
    base_hash = compute_request_hash("acc_01", "dQw4w9WgXcQ", "Cap", None, False)
    explicit_none = compute_request_hash("acc_01", "dQw4w9WgXcQ", "Cap", None, False, None, None)
    clip_hash = compute_request_hash("acc_01", "dQw4w9WgXcQ", "Cap", None, False, 10.0, 40.0)
    assert base_hash == explicit_none
    assert clip_hash != base_hash

    orch, _state = setup_ig_orchestrator(tmp_path)
    orch.store.create_account(
        account_id="acc_01",
        label="Main",
        handle="@main",
        posting_mode="auto_post",
        cooldown_minutes=0,
        daily_cap=10,
        status="ready",
    )
    with patch.object(orch, "_schedule_media_job", return_value=None):
        first = await orch.submit_reel(
            account_id="acc_01",
            youtube_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            caption="Clip 1",
            idempotency_key="idem-clip-0001",
            clip_start_sec=10.0,
            clip_end_sec=40.0,
        )
        second = await orch.submit_reel(
            account_id="acc_01",
            youtube_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            caption="Clip 2",
            idempotency_key="idem-clip-0002",
            clip_start_sec=50.0,
            clip_end_sec=80.0,
        )
        assert first["job_id"] != second["job_id"]

        with pytest.raises(SidecarError) as exc:
            await orch.submit_reel(
                account_id="acc_01",
                youtube_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                caption="Clip 1 dup",
                idempotency_key="idem-clip-0003",
                clip_start_sec=10.0,
                clip_end_sec=40.0,
            )
        assert exc.value.code == "DUPLICATE_CONTENT"
    orch.store.close()


def test_migration_adds_clip_columns_and_rebuilds_dedup_index(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE accounts_meta (
            account_id TEXT PRIMARY KEY,
            label TEXT NOT NULL,
            handle TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'needs_auth',
            posting_mode TEXT NOT NULL DEFAULT 'approval_required',
            cooldown_minutes INTEGER NOT NULL DEFAULT 15,
            daily_cap INTEGER NOT NULL DEFAULT 5,
            style_hint TEXT,
            last_login_at TEXT,
            last_error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE jobs (
            job_id TEXT PRIMARY KEY,
            account_id TEXT NOT NULL,
            idempotency_key TEXT NOT NULL UNIQUE,
            request_hash TEXT NOT NULL,
            video_id TEXT NOT NULL,
            canonical_url TEXT NOT NULL,
            title TEXT,
            caption TEXT NOT NULL,
            cover_timestamp_sec REAL,
            force_repost INTEGER NOT NULL DEFAULT 0,
            approval_required INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL,
            progress_pct INTEGER NOT NULL DEFAULT 0,
            warnings_json TEXT NOT NULL DEFAULT '[]',
            local_video_path TEXT,
            local_cover_path TEXT,
            ig_media_id TEXT,
            ig_permalink TEXT,
            error_code TEXT,
            error_message TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE UNIQUE INDEX idx_jobs_active_dedup
            ON jobs(account_id, video_id)
            WHERE force_repost = 0 AND status NOT IN ('failed', 'rejected', 'cancelled');
        INSERT INTO accounts_meta VALUES (
            'acc_1', 'Main', '@main', 'ready', 'approval_required', 15, 5,
            NULL, NULL, NULL, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
        );
        INSERT INTO jobs VALUES (
            'job_legacy', 'acc_1', 'idem-legacy', 'h0', 'dQw4w9WgXcQ',
            'https://www.youtube.com/watch?v=dQw4w9WgXcQ', 'Old', 'Legacy',
            NULL, 0, 1, 'succeeded', 100, '[]', NULL, NULL, 'm1', NULL, NULL, NULL,
            '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
        );
        """
    )
    conn.close()

    store = JobStore(db_path)
    try:
        legacy = store.get_job("job_legacy")
        assert legacy is not None
        assert legacy["clip_start_sec"] is None
        assert legacy["clip_end_sec"] is None
        assert legacy["reframe_mode"] == "original"

        j1, d1 = store.create_or_dedup_job(
            account_id="acc_1",
            idempotency_key="idem-mig-0001",
            video_id="dQw4w9WgXcQ",
            canonical_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            caption="Clip A",
            cover_timestamp_sec=None,
            clip_start_sec=10.0,
            clip_end_sec=30.0,
            force_repost=False,
            approval_required=True,
        )
        j2, d2 = store.create_or_dedup_job(
            account_id="acc_1",
            idempotency_key="idem-mig-0002",
            video_id="dQw4w9WgXcQ",
            canonical_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            caption="Clip B",
            cover_timestamp_sec=None,
            clip_start_sec=40.0,
            clip_end_sec=60.0,
            force_repost=False,
            approval_required=True,
        )
        assert not d1 and not d2
        assert j1["job_id"] != j2["job_id"]
        assert j1["clip_start_sec"] == 10.0
        assert j2["clip_end_sec"] == 60.0

        idx_sql = store._conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'idx_jobs_active_dedup'"
        ).fetchone()[0]
        assert "clip_start_sec" in idx_sql
        assert "clip_end_sec" in idx_sql
    finally:
        store.close()
