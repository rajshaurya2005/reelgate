"""Backward-compatible media pipeline facade re-exporting focused engine modules."""

from __future__ import annotations

from sidecar.engine.media_filters import (
    build_download_sections_args,
    build_trim_args,
    compute_clip_download_window,
    filter_reframe_warnings,
)
from sidecar.engine.media_models import ProbeResult, VideoMetadata
from sidecar.engine.media_transcode import (
    build_ffmpeg_transcode_args,
    extract_cover,
    needs_transcode,
    parse_ffprobe_output,
    prepare_reel_media,
    probe_media,
)
from sidecar.engine.subprocess_runner import get_binary_version, run_subprocess
from sidecar.engine.url_validation import (
    ALLOWED_SAMPLE_RATES,
    ALLOWED_YOUTUBE_HOSTS,
    ASPECT_TOLERANCE,
    MAX_DURATION_SEC,
    MAX_OUTPUT_BYTES,
    MAX_OUTPUT_HEIGHT,
    MAX_OUTPUT_WIDTH,
    MIN_DURATION_SEC,
    TARGET_NINE_SIXTEEN,
    VIDEO_ID_RE,
    canonicalize_youtube_url,
    evaluate_reel_compatibility,
    format_aspect_ratio,
    validate_resolved_webpage_url,
)
from sidecar.engine.ytdlp_runner import (
    download_video,
    inspect_video_metadata,
    parse_ytdlp_metadata,
)

__all__ = [
    "ALLOWED_SAMPLE_RATES",
    "ALLOWED_YOUTUBE_HOSTS",
    "ASPECT_TOLERANCE",
    "MAX_DURATION_SEC",
    "MAX_OUTPUT_BYTES",
    "MAX_OUTPUT_HEIGHT",
    "MAX_OUTPUT_WIDTH",
    "MIN_DURATION_SEC",
    "TARGET_NINE_SIXTEEN",
    "VIDEO_ID_RE",
    "ProbeResult",
    "VideoMetadata",
    "build_download_sections_args",
    "build_ffmpeg_transcode_args",
    "build_trim_args",
    "canonicalize_youtube_url",
    "compute_clip_download_window",
    "download_video",
    "evaluate_reel_compatibility",
    "extract_cover",
    "filter_reframe_warnings",
    "format_aspect_ratio",
    "get_binary_version",
    "inspect_video_metadata",
    "needs_transcode",
    "parse_ffprobe_output",
    "parse_ytdlp_metadata",
    "prepare_reel_media",
    "probe_media",
    "run_subprocess",
    "validate_resolved_webpage_url",
]
