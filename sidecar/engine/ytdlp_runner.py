"""yt-dlp metadata inspection and media download runner."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from sidecar.engine.media_filters import build_download_sections_args
from sidecar.engine.media_models import VideoMetadata
from sidecar.engine.subprocess_runner import run_subprocess
from sidecar.engine.url_validation import (
    canonicalize_youtube_url,
    evaluate_reel_compatibility,
    format_aspect_ratio,
    validate_resolved_webpage_url,
)
from sidecar.engine.workspace import ProcessRegistry
from sidecar.security import SidecarError, redact_text


def parse_ytdlp_metadata(raw_json: str, video_id: str, canonical_url: str) -> VideoMetadata:
    try:
        info = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise SidecarError(
            "MEDIA_UNSUPPORTED", "Failed to parse video metadata from yt-dlp."
        ) from exc

    if info.get("_type") == "playlist":
        raise SidecarError("INVALID_URL", "Playlist URLs are not supported.")

    validate_resolved_webpage_url(info.get("webpage_url"))

    duration = float(info.get("duration") or 0.0)
    width = int(info.get("width") or 0)
    height = int(info.get("height") or 0)
    if (width == 0 or height == 0) and isinstance(info.get("requested_formats"), list):
        for fmt in info["requested_formats"]:
            if fmt.get("width") and fmt.get("height"):
                width = int(fmt["width"])
                height = int(fmt["height"])
                break
    compatible, warnings = evaluate_reel_compatibility(duration, width, height)
    return VideoMetadata(
        video_id=video_id,
        canonical_url=canonical_url,
        title=str(info.get("title") or video_id),
        duration_sec=duration,
        width=width,
        height=height,
        aspect_ratio=format_aspect_ratio(width, height),
        reel_compatible=compatible,
        warnings=warnings,
    )


async def inspect_video_metadata(youtube_url: str, ytdlp_path: str) -> VideoMetadata:
    video_id, canonical_url = canonicalize_youtube_url(youtube_url)
    args = [
        ytdlp_path,
        "--no-playlist",
        "--no-exec",
        "--dump-single-json",
        "--skip-download",
        "--no-warnings",
        "--socket-timeout",
        "15",
        "--",
        canonical_url,
    ]
    code, stdout, stderr = await run_subprocess(args, timeout_sec=30.0)
    if code != 0:
        err_msg = redact_text(stderr.decode("utf-8", errors="replace").strip())
        raise SidecarError(
            "MEDIA_UNSUPPORTED",
            f"Unable to inspect video metadata: {err_msg or 'yt-dlp failed'}",
        )
    return parse_ytdlp_metadata(stdout.decode("utf-8", errors="replace"), video_id, canonical_url)


async def download_video(
    canonical_url: str,
    dest_dir: Path,
    ytdlp_path: str,
    *,
    clip_start_sec: float | None = None,
    clip_end_sec: float | None = None,
    process_registry: ProcessRegistry | None = None,
    job_id: str | None = None,
) -> Path:
    _, verified_canonical = canonicalize_youtube_url(canonical_url)
    output_template = str(dest_dir / "source.%(ext)s")
    args = [
        ytdlp_path,
        "--no-playlist",
        "--no-exec",
        "--no-warnings",
        "--max-filesize",
        "200M",
        "--socket-timeout",
        "20",
        *build_download_sections_args(clip_start_sec, clip_end_sec),
        "-f",
        "bestvideo[vcodec^=avc1][ext=mp4]+bestaudio[acodec^=mp4a][ext=m4a]/"
        "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
        "--merge-output-format",
        "mp4",
        "-o",
        output_template,
        "--",
        verified_canonical,
    ]
    code, _stdout, stderr = await run_subprocess(
        args,
        timeout_sec=300.0,
        process_registry=process_registry,
        job_id=job_id,
    )
    if code != 0:
        err_msg = redact_text(stderr.decode("utf-8", errors="replace").strip())
        raise SidecarError(
            "MEDIA_UNSUPPORTED",
            f"Video download failed: {err_msg or 'yt-dlp exited non-zero'}",
        )
    candidates = await asyncio.to_thread(
        lambda: sorted(
            p for p in dest_dir.iterdir() if p.is_file() and p.name.startswith("source.")
        )
    )
    if not candidates:
        raise SidecarError(
            "MEDIA_UNSUPPORTED", "Download completed without producing a media file."
        )
    return candidates[0]
