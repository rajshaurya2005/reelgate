"""ffprobe inspection, conditional ffmpeg transcode/remux, and cover frame extraction."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from sidecar.engine.media_models import ProbeResult
from sidecar.engine.subprocess_runner import run_subprocess
from sidecar.engine.url_validation import (
    ALLOWED_SAMPLE_RATES,
    MAX_OUTPUT_BYTES,
    MAX_OUTPUT_HEIGHT,
    MAX_OUTPUT_WIDTH,
    evaluate_reel_compatibility,
)
from sidecar.engine.workspace import ProcessRegistry
from sidecar.security import SidecarError, redact_text

logger = logging.getLogger("sidecar.media")

_TARGET_SIZE_BYTES_FOR_BITRATE = 85 * 1024 * 1024


def parse_ffprobe_output(raw_json: str, file_path: Path) -> ProbeResult:
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise SidecarError("MEDIA_UNSUPPORTED", "Failed to parse ffprobe output.") from exc

    streams = data.get("streams") or []
    fmt = data.get("format") or {}

    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video_stream is None:
        raise SidecarError("MEDIA_UNSUPPORTED", "Media file does not contain a video stream.")
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    duration_raw = fmt.get("duration") or video_stream.get("duration") or 0.0
    duration_sec = float(duration_raw)
    width = int(video_stream.get("width") or 0)
    height = int(video_stream.get("height") or 0)
    video_codec = str(video_stream.get("codec_name") or "").lower()
    pix_fmt = str(video_stream.get("pix_fmt") or "").lower()
    video_profile = str(video_stream.get("profile") or "").lower()

    has_audio = audio_stream is not None
    audio_codec = str(audio_stream.get("codec_name") or "").lower() if audio_stream else ""
    audio_sample_rate = int(audio_stream.get("sample_rate") or 0) if audio_stream else 0

    size_bytes = int(fmt.get("size") or (file_path.stat().st_size if file_path.exists() else 0))

    compatible, warnings = evaluate_reel_compatibility(duration_sec, width, height)
    if not compatible:
        raise SidecarError("MEDIA_UNSUPPORTED", " ".join(warnings))

    return ProbeResult(
        duration_sec=duration_sec,
        width=width,
        height=height,
        video_codec=video_codec,
        pix_fmt=pix_fmt,
        video_profile=video_profile,
        has_audio=has_audio,
        audio_codec=audio_codec,
        audio_sample_rate=audio_sample_rate,
        size_bytes=size_bytes,
        container_ext=file_path.suffix.lower(),
        warnings=warnings,
    )


async def probe_media(file_path: Path, ffprobe_path: str) -> ProbeResult:
    args = [
        ffprobe_path,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        "--",
        str(file_path),
    ]
    code, stdout, stderr = await run_subprocess(args, timeout_sec=30.0)
    if code != 0:
        err_msg = redact_text(stderr.decode("utf-8", errors="replace").strip())
        raise SidecarError(
            "MEDIA_UNSUPPORTED",
            f"ffprobe failed: {err_msg or 'unable to inspect media'}",
        )
    return parse_ffprobe_output(stdout.decode("utf-8", errors="replace"), file_path)


def needs_transcode(probe: ProbeResult) -> bool:
    if probe.container_ext != ".mp4":
        return True
    if probe.video_codec != "h264" or probe.pix_fmt != "yuv420p":
        return True
    if probe.width > MAX_OUTPUT_WIDTH or probe.height > MAX_OUTPUT_HEIGHT:
        return True
    if probe.size_bytes > MAX_OUTPUT_BYTES:
        return True
    if probe.has_audio:
        if probe.audio_codec != "aac":
            return True
        if probe.audio_sample_rate not in ALLOWED_SAMPLE_RATES:
            return True
    return False


def build_ffmpeg_transcode_args(
    input_path: Path,
    output_path: Path,
    probe: ProbeResult,
    ffmpeg_path: str,
) -> list[str]:
    vf_filter = (
        f"scale=w='min({MAX_OUTPUT_WIDTH},iw)':h='min({MAX_OUTPUT_HEIGHT},ih)'"
        ":force_original_aspect_ratio=decrease,"
        "scale=trunc(iw/2)*2:trunc(ih/2)*2"
    )
    args = [
        ffmpeg_path,
        "-y",
        "-i",
        str(input_path),
        "-vf",
        vf_filter,
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-profile:v",
        "high",
        "-level",
        "4.1",
        "-preset",
        "medium",
    ]
    if probe.size_bytes > MAX_OUTPUT_BYTES and probe.duration_sec > 0:
        target_total_kbps = int((_TARGET_SIZE_BYTES_FOR_BITRATE * 8) / probe.duration_sec / 1000)
        video_kbps = max(500, target_total_kbps - 128)
        args.extend(
            [
                "-b:v",
                f"{video_kbps}k",
                "-maxrate",
                f"{video_kbps}k",
                "-bufsize",
                f"{video_kbps * 2}k",
            ]
        )
    else:
        args.extend(["-crf", "23"])

    if probe.has_audio:
        target_ar = 44100 if probe.audio_sample_rate == 44100 else 48000
        args.extend(
            [
                "-c:a",
                "aac",
                "-profile:a",
                "aac_low",
                "-ar",
                str(target_ar),
                "-b:a",
                "128k",
            ]
        )
    else:
        args.append("-an")

    args.extend(["-movflags", "+faststart", str(output_path)])
    return args


async def prepare_reel_media(
    source_path: Path,
    dest_dir: Path,
    ffmpeg_path: str,
    ffprobe_path: str,
    *,
    process_registry: ProcessRegistry | None = None,
    job_id: str | None = None,
) -> tuple[Path, ProbeResult]:
    probe = await probe_media(source_path, ffprobe_path)
    reel_path = dest_dir / "reel.mp4"

    if needs_transcode(probe):
        args = build_ffmpeg_transcode_args(source_path, reel_path, probe, ffmpeg_path)
        timeout = 300.0
        action = "transcode"
    else:
        args = [
            ffmpeg_path,
            "-y",
            "-i",
            str(source_path),
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(reel_path),
        ]
        timeout = 60.0
        action = "remux"

    code, _stdout, stderr = await run_subprocess(
        args,
        timeout_sec=timeout,
        process_registry=process_registry,
        job_id=job_id,
    )
    if code != 0:
        err_msg = redact_text(stderr.decode("utf-8", errors="replace").strip())
        raise SidecarError(
            "MEDIA_UNSUPPORTED",
            f"ffmpeg {action} failed: {err_msg or 'unknown error'}",
        )

    exists_reel, size_bytes = await asyncio.to_thread(
        lambda: (reel_path.exists(), reel_path.stat().st_size if reel_path.exists() else 0)
    )
    if not exists_reel:
        raise SidecarError("MEDIA_UNSUPPORTED", "Prepared reel file is missing.")
    if size_bytes > MAX_OUTPUT_BYTES:
        raise SidecarError(
            "MEDIA_UNSUPPORTED",
            f"Prepared video exceeds 100 MB limit ({size_bytes / (1024 * 1024):.1f} MB).",
        )

    def _cleanup_source() -> None:
        if source_path.resolve() != reel_path.resolve():
            source_path.unlink(missing_ok=True)

    await asyncio.to_thread(_cleanup_source)
    return reel_path, probe


async def extract_cover(
    video_path: Path,
    cover_path: Path,
    ffmpeg_path: str,
    *,
    timestamp_sec: float | None = None,
    duration_sec: float = 0.0,
    process_registry: ProcessRegistry | None = None,
    job_id: str | None = None,
) -> Path:
    if timestamp_sec is not None:
        ts = max(0.0, float(timestamp_sec))
        if duration_sec > 0.2:
            ts = min(ts, duration_sec - 0.1)
    else:
        ts = min(1.0, max(0.0, duration_sec / 2.0)) if duration_sec > 0 else 0.0

    args = [
        ffmpeg_path,
        "-y",
        "-ss",
        f"{ts:.3f}",
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        "-q:v",
        "2",
        str(cover_path),
    ]
    code, _stdout, stderr = await run_subprocess(
        args,
        timeout_sec=30.0,
        process_registry=process_registry,
        job_id=job_id,
    )
    cover_exists = await asyncio.to_thread(cover_path.exists)
    if code != 0 or not cover_exists:
        err_msg = redact_text(stderr.decode("utf-8", errors="replace").strip())
        logger.warning("Cover extraction failed (non-fatal): %s", err_msg)
    return cover_path
