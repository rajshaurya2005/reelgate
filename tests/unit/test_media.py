from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from sidecar.engine.media import (
    build_ffmpeg_transcode_args,
    canonicalize_youtube_url,
    needs_transcode,
    parse_ffprobe_output,
    parse_ytdlp_metadata,
)
from sidecar.engine.workspace import ProcessRegistry, WorkspaceManager
from sidecar.security import SidecarError


@pytest.mark.parametrize(
    ("url", "expected_id"),
    [
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://youtube.com/watch?v=dQw4w9WgXcQ&si=abc123", "dQw4w9WgXcQ"),
        ("https://m.youtube.com/watch?v=dQw4w9WgXcQ&t=12", "dQw4w9WgXcQ"),
        ("https://youtu.be/dQw4w9WgXcQ?si=share", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/shorts/AbCdEf123_-", "AbCdEf123_-"),
    ],
)
def test_canonicalize_youtube_url_valid(url: str, expected_id: str) -> None:
    vid, canonical = canonicalize_youtube_url(url)
    assert vid == expected_id
    assert canonical == f"https://www.youtube.com/watch?v={expected_id}"


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "file:///etc/passwd",
        "https://127.0.0.1/watch?v=dQw4w9WgXcQ",
        "https://10.0.0.1/watch?v=dQw4w9WgXcQ",
        "https://192.168.1.5/watch?v=dQw4w9WgXcQ",
        "https://[::1]/watch?v=dQw4w9WgXcQ",
        "https://evil.com/watch?v=dQw4w9WgXcQ",
        "https://youtube.com.evil.com/watch?v=dQw4w9WgXcQ",
        "https://www.youtube.com/playlist?list=PL12345",
        "https://www.youtube.com/watch?list=PL12345",
        "https://www.youtube.com/watch?v=short",
        "https://user:pass@www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://www.youtube.com:8443/watch?v=dQw4w9WgXcQ",
        "https://youtu.be/dQw4w9WgXcQ/extra",
        "not-a-url",
    ],
)
def test_canonicalize_youtube_url_rejected(bad_url: str) -> None:
    with pytest.raises(SidecarError) as exc:
        canonicalize_youtube_url(bad_url)
    assert exc.value.code == "INVALID_URL"


def test_parse_ytdlp_metadata_rejects_redirect_and_warns_landscape() -> None:
    redirect_json = json.dumps(
        {
            "id": "dQw4w9WgXcQ",
            "title": "Redirected",
            "duration": 30,
            "width": 1080,
            "height": 1920,
            "webpage_url": "https://evil.example/video.mp4",
        }
    )
    with pytest.raises(SidecarError) as exc:
        parse_ytdlp_metadata(
            redirect_json, "dQw4w9WgXcQ", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        )
    assert exc.value.code == "INVALID_URL"

    landscape_json = json.dumps(
        {
            "id": "dQw4w9WgXcQ",
            "title": "Landscape Clip",
            "duration": 45,
            "width": 1920,
            "height": 1080,
            "webpage_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        }
    )
    meta = parse_ytdlp_metadata(
        landscape_json, "dQw4w9WgXcQ", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    )
    assert meta.reel_compatible is True
    assert meta.aspect_ratio == "16:9"
    assert any("non-9:16" in w for w in meta.warnings)

    short_json = json.dumps(
        {
            "id": "dQw4w9WgXcQ",
            "title": "Too Short",
            "duration": 2.1,
            "width": 1080,
            "height": 1920,
            "webpage_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        }
    )
    meta_short = parse_ytdlp_metadata(
        short_json, "dQw4w9WgXcQ", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    )
    assert meta_short.reel_compatible is False


def test_ffprobe_bounds_and_vp9_opus_transcode_args(tmp_path: Path) -> None:
    media_file = tmp_path / "source.webm"
    media_file.write_bytes(b"fake")

    vp9_json = json.dumps(
        {
            "format": {"duration": "25.0", "size": "5000000"},
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "vp9",
                    "pix_fmt": "yuv420p",
                    "width": 1920,
                    "height": 1080,
                },
                {
                    "codec_type": "audio",
                    "codec_name": "opus",
                    "sample_rate": "48000",
                },
            ],
        }
    )
    probe = parse_ffprobe_output(vp9_json, media_file)
    assert any("non-9:16" in w for w in probe.warnings)
    assert needs_transcode(probe) is True

    args = build_ffmpeg_transcode_args(media_file, tmp_path / "reel.mp4", probe, "/usr/bin/ffmpeg")
    joined = " ".join(args)
    assert "-c:v libx264" in joined
    assert "-pix_fmt yuv420p" in joined
    assert "-profile:v high -level 4.1" in joined
    assert "-c:a aac -profile:a aac_low" in joined
    assert "-movflags +faststart" in joined
    assert "crop=" not in joined
    assert "pad=" not in joined

    for bad_dur in ("2.5", "181.0"):
        bad_json = json.dumps(
            {
                "format": {"duration": bad_dur, "size": "1000"},
                "streams": [
                    {
                        "codec_type": "video",
                        "codec_name": "h264",
                        "pix_fmt": "yuv420p",
                        "width": 1080,
                        "height": 1920,
                    }
                ],
            }
        )
        with pytest.raises(SidecarError) as exc:
            parse_ffprobe_output(bad_json, media_file)
        assert exc.value.code == "MEDIA_UNSUPPORTED"


def test_workspace_isolation_traversal_and_sweeper(tmp_path: Path) -> None:
    ws = WorkspaceManager(tmp_path)
    d = ws.create_job_dir("job_01JTEST1234567890")
    assert d.exists()
    assert ws.is_within_root(d)
    assert (d.stat().st_mode & 0o777) == 0o700

    for bad_id in ("../escape", "job_../../etc", "notjob_12345", "job_abc/def"):
        with pytest.raises(SidecarError) as exc:
            ws.job_dir(bad_id)
        assert exc.value.code == "INVALID_PATH"

    assert not ws.is_within_root(tmp_path / "jobs.db")
    assert not ws.is_within_root(ws.root)

    orphan = ws.create_job_dir("job_01JORPHAN12345678")
    stale_active = ws.create_job_dir("job_01JSTALE123456789")
    old_ts = 1000.0
    os.utime(stale_active, (old_ts, old_ts))

    removed = ws.sweep_orphans({"job_01JTEST1234567890"}, max_age_sec=86400.0)
    assert "job_01JORPHAN12345678" in removed
    assert "job_01JSTALE123456789" in removed
    assert d.exists()
    assert not orphan.exists()
    assert not stale_active.exists()

    ws.cleanup_job_dir("job_01JTEST1234567890")
    assert not d.exists()


async def test_process_registry_kills_process_group() -> None:
    reg = ProcessRegistry()
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import time; time.sleep(30)",
        start_new_session=True,
    )
    reg.register("job_01JKILLTEST12345", proc)
    assert reg.kill_job("job_01JKILLTEST12345") is True
    rc = await asyncio.wait_for(proc.wait(), timeout=3.0)
    assert rc != 0
