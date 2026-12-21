"""Clip download window, reframe filtergraphs, transcode decision, and ffmpeg arg helpers."""

from __future__ import annotations

from pathlib import Path

from sidecar.engine.media_models import ProbeResult
from sidecar.engine.url_validation import (
    ALLOWED_SAMPLE_RATES,
    MAX_OUTPUT_BYTES,
    MAX_OUTPUT_HEIGHT,
    MAX_OUTPUT_WIDTH,
)
from sidecar.security import SidecarError

CLIP_DOWNLOAD_PAD_SEC = 2.0
_TARGET_SIZE_BYTES_FOR_BITRATE = 85 * 1024 * 1024
REFRAME_MODES = frozenset({"original", "center_crop", "blur_pad"})

CENTER_CROP_FILTER = (
    f"scale={MAX_OUTPUT_WIDTH}:{MAX_OUTPUT_HEIGHT}:force_original_aspect_ratio=increase,"
    f"crop={MAX_OUTPUT_WIDTH}:{MAX_OUTPUT_HEIGHT},setsar=1"
)
BLUR_PAD_FILTER_COMPLEX = (
    "[0:v]split=2[bg][fg];"
    f"[bg]scale={MAX_OUTPUT_WIDTH}:{MAX_OUTPUT_HEIGHT}:force_original_aspect_ratio=increase,"
    f"crop={MAX_OUTPUT_WIDTH}:{MAX_OUTPUT_HEIGHT},boxblur=20:5[bgb];"
    f"[fg]scale={MAX_OUTPUT_WIDTH}:{MAX_OUTPUT_HEIGHT}:force_original_aspect_ratio=decrease"
    "[fgscaled];"
    "[bgb][fgscaled]overlay=(W-w)/2:(H-h)/2,setsar=1[vout]"
)


def compute_clip_download_window(
    clip_start_sec: float,
    clip_end_sec: float,
) -> tuple[float, float, float]:
    padded_start = max(0.0, float(clip_start_sec) - CLIP_DOWNLOAD_PAD_SEC)
    padded_end = float(clip_end_sec) + CLIP_DOWNLOAD_PAD_SEC
    return padded_start, padded_end, padded_start


def build_download_sections_args(
    clip_start_sec: float | None,
    clip_end_sec: float | None,
) -> list[str]:
    if clip_start_sec is None or clip_end_sec is None:
        return []
    padded_start, padded_end, _offset = compute_clip_download_window(clip_start_sec, clip_end_sec)
    return ["--download-sections", f"*{padded_start:.3f}-{padded_end:.3f}"]


def build_trim_args(
    clip_start_sec: float | None,
    clip_end_sec: float | None,
    download_offset_sec: float = 0.0,
) -> tuple[list[str], list[str]]:
    if clip_start_sec is None or clip_end_sec is None:
        return [], []
    relative_start = max(0.0, float(clip_start_sec) - float(download_offset_sec))
    clip_duration = float(clip_end_sec) - float(clip_start_sec)
    return ["-ss", f"{relative_start:.3f}"], ["-t", f"{clip_duration:.3f}"]


def filter_reframe_warnings(warnings: list[str], reframe_mode: str) -> list[str]:
    if reframe_mode not in {"center_crop", "blur_pad"}:
        return list(warnings)
    return [
        w for w in warnings if "non-9:16" not in w.lower() and "uploaded as-is" not in w.lower()
    ]


def needs_transcode(
    probe: ProbeResult,
    *,
    clip_start_sec: float | None = None,
    clip_end_sec: float | None = None,
    reframe_mode: str = "original",
) -> bool:
    if reframe_mode != "original":
        return True
    if clip_start_sec is not None and clip_end_sec is not None:
        return True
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


def _build_filter_args(reframe_mode: str, has_audio: bool) -> list[str]:
    if reframe_mode not in REFRAME_MODES:
        raise SidecarError("INVALID_REQUEST", f"Invalid reframe_mode: {reframe_mode}")
    if reframe_mode == "blur_pad":
        args = ["-filter_complex", BLUR_PAD_FILTER_COMPLEX, "-map", "[vout]"]
        if has_audio:
            args.extend(["-map", "0:a?"])
        return args
    if reframe_mode == "center_crop":
        return ["-vf", CENTER_CROP_FILTER]
    vf_filter = (
        f"scale=w='min({MAX_OUTPUT_WIDTH},iw)':h='min({MAX_OUTPUT_HEIGHT},ih)'"
        ":force_original_aspect_ratio=decrease,"
        "scale=trunc(iw/2)*2:trunc(ih/2)*2"
    )
    return ["-vf", vf_filter]


def build_ffmpeg_transcode_args(
    input_path: Path,
    output_path: Path,
    probe: ProbeResult,
    ffmpeg_path: str,
    *,
    clip_start_sec: float | None = None,
    clip_end_sec: float | None = None,
    download_offset_sec: float = 0.0,
    reframe_mode: str = "original",
) -> list[str]:
    trim_input, trim_output = build_trim_args(clip_start_sec, clip_end_sec, download_offset_sec)
    args = [
        ffmpeg_path,
        "-y",
        *trim_input,
        "-i",
        str(input_path),
        *_build_filter_args(reframe_mode, probe.has_audio),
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
    effective_duration = (
        float(clip_end_sec) - float(clip_start_sec)
        if clip_start_sec is not None and clip_end_sec is not None
        else probe.duration_sec
    )
    if probe.size_bytes > MAX_OUTPUT_BYTES and effective_duration > 0:
        target_total_kbps = int((_TARGET_SIZE_BYTES_FOR_BITRATE * 8) / effective_duration / 1000)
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

    args.extend([*trim_output, "-movflags", "+faststart", str(output_path)])
    return args
