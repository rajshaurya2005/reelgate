"""Media pipeline: strict YouTube URL canonicalization, yt-dlp, ffprobe, ffmpeg transcode & cover."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from sidecar.engine.workspace import ProcessRegistry
from sidecar.security import SidecarError, redact_text

logger = logging.getLogger("sidecar.media")

ALLOWED_YOUTUBE_HOSTS = frozenset({"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"})
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")

MIN_DURATION_SEC = 3.0
MAX_DURATION_SEC = 180.0
MAX_OUTPUT_WIDTH = 1080
MAX_OUTPUT_HEIGHT = 1920
MAX_OUTPUT_BYTES = 100 * 1024 * 1024  # 100 MB
TARGET_NINE_SIXTEEN = 9.0 / 16.0
ASPECT_TOLERANCE = 0.08
ALLOWED_SAMPLE_RATES = frozenset({44100, 48000})


def _is_ip_literal(hostname: str) -> bool:
    stripped = hostname.strip("[]")
    try:
        ipaddress.ip_address(stripped)
        return True
    except ValueError:
        return False


def canonicalize_youtube_url(raw_url: str) -> tuple[str, str]:
    """Validate and canonicalize a YouTube URL to (video_id, canonical_url).

    Rejects non-HTTPS, non-YouTube hosts, IP literals (loopback/RFC1918/etc.),
    playlists without a video ID, userinfo, non-443 ports, and invalid video IDs.
    """
    if not isinstance(raw_url, str):
        raise SidecarError("INVALID_URL", "youtube_url must be a string.")
    url = raw_url.strip()
    if not url or any(ch.isspace() or ord(ch) < 32 for ch in url):
        raise SidecarError("INVALID_URL", "URL contains invalid characters.")

    parsed = urlsplit(url)
    if parsed.scheme.lower() != "https":
        raise SidecarError("INVALID_URL", "Only https:// YouTube URLs are allowed.")
    if parsed.username is not None or parsed.password is not None:
        raise SidecarError("INVALID_URL", "URLs with embedded credentials are not allowed.")
    if parsed.port is not None and parsed.port != 443:
        raise SidecarError("INVALID_URL", "Non-standard ports are not allowed.")

    hostname = (parsed.hostname or "").lower()
    if not hostname or _is_ip_literal(hostname):
        raise SidecarError("INVALID_URL", "IP literal and empty hostnames are blocked.")
    if hostname not in ALLOWED_YOUTUBE_HOSTS:
        raise SidecarError(
            "INVALID_URL",
            f"Host '{hostname}' is not in the YouTube allowlist.",
        )

    video_id: str | None = None
    path = parsed.path or "/"
    segments = [seg for seg in path.split("/") if seg]

    if hostname == "youtu.be":
        if len(segments) == 1:
            video_id = segments[0]
        else:
            raise SidecarError("INVALID_URL", "Invalid youtu.be video path.")
    else:
        if path == "/watch" or path == "/watch/":
            query = parse_qs(parsed.query, keep_blank_values=False)
            v_vals = query.get("v")
            if v_vals and len(v_vals) >= 1:
                video_id = v_vals[0]
            else:
                raise SidecarError("INVALID_URL", "YouTube watch URL is missing a valid 'v' video ID.")
        elif len(segments) >= 2 and segments[0] == "shorts" and len(segments) == 2:
            video_id = segments[1]
        elif segments and segments[0] == "playlist":
            raise SidecarError("INVALID_URL", "Playlist URLs without a single video ID are not allowed.")
        else:
            raise SidecarError(
                "INVALID_URL",
                "Unsupported YouTube URL format. Use /watch?v=<id>, /shorts/<id>, or youtu.be/<id>.",
            )

    if not video_id or not VIDEO_ID_RE.match(video_id):
        raise SidecarError("INVALID_URL", "YouTube video ID must match ^[A-Za-z0-9_-]{11}$.")

    return video_id, f"https://www.youtube.com/watch?v={video_id}"


def format_aspect_ratio(width: int, height: int) -> str:
    if width <= 0 or height <= 0:
        return "0:0"
    divisor = math.gcd(width, height)
    return f"{width // divisor}:{height // divisor}"


def evaluate_reel_compatibility(
    duration_sec: float, width: int, height: int
) -> tuple[bool, list[str]]:
    """Evaluate duration and aspect ratio compatibility per contract §1.

    Landscape / non-9:16 videos remain compatible and are uploaded as-is with a warning.
    Durations outside [3, 180] seconds are incompatible.
    """
    warnings: list[str] = []
    compatible = True

    if duration_sec < MIN_DURATION_SEC:
        compatible = False
        warnings.append(
            f"Duration {duration_sec:.1f}s is below the minimum of {MIN_DURATION_SEC:.0f}s."
        )
    elif duration_sec > MAX_DURATION_SEC:
        compatible = False
        warnings.append(
            f"Duration {duration_sec:.1f}s exceeds the maximum of {MAX_DURATION_SEC:.0f}s."
        )

    if width > 0 and height > 0:
        ratio = width / height
        if width > height or abs(ratio - TARGET_NINE_SIXTEEN) > ASPECT_TOLERANCE:
            warnings.append(
                f"Video is non-9:16 ({width}x{height}, {format_aspect_ratio(width, height)}); "
                "it will be uploaded as-is without cropping or padding."
            )
    return compatible, warnings


@dataclass
class VideoMetadata:
    video_id: str
    canonical_url: str
    title: str
    duration_sec: float
    width: int
    height: int
    aspect_ratio: str
    reel_compatible: bool
    warnings: list[str] = field(default_factory=list)


@dataclass
class ProbeResult:
    duration_sec: float
    width: int
    height: int
    video_codec: str
    pix_fmt: str
    video_profile: str
    has_audio: bool
    audio_codec: str
    audio_sample_rate: int
    size_bytes: int
    container_ext: str
    warnings: list[str] = field(default_factory=list)


async def _run_subprocess(
    args: list[str],
    *,
    timeout_sec: float = 180.0,
    process_registry: ProcessRegistry | None = None,
    job_id: str | None = None,
) -> tuple[int, bytes, bytes]:
    """Run subprocess using array-argv (shell=False) in its own process group."""
    kwargs: dict[str, Any] = {
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
    }
    if os.name == "posix":
        kwargs["start_new_session"] = True
    proc = await asyncio.create_subprocess_exec(*args, **kwargs)
    if process_registry is not None and job_id is not None:
        process_registry.register(job_id, proc)
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
        return int(proc.returncode or 0), stdout, stderr
    except TimeoutError as exc:
        if process_registry is not None and job_id is not None:
            process_registry.kill_job(job_id)
        else:
            try:
                proc.kill()
            except OSError:
                pass
        await proc.wait()
        raise SidecarError(
            "MEDIA_UNSUPPORTED",
            f"Media command timed out after {timeout_sec:.0f}s.",
            http_status=504,
        ) from exc
    finally:
        if process_registry is not None and job_id is not None:
            process_registry.unregister(job_id, proc)


async def get_binary_version(binary_path: str, flag: str = "--version") -> str | None:
    if not binary_path:
        return None
    try:
        code, stdout, stderr = await _run_subprocess([binary_path, flag], timeout_sec=5.0)
        if code != 0:
            return None
        text = (stdout or stderr).decode("utf-8", errors="replace").strip()
        return text.splitlines()[0].strip() if text else None
    except Exception:
        return None


def _validate_resolved_webpage_url(webpage_url: str | None) -> None:
    if not webpage_url:
        return
    parsed = urlsplit(webpage_url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https" or host not in ALLOWED_YOUTUBE_HOSTS:
        raise SidecarError(
            "INVALID_URL",
            f"Redirect target host '{host or 'unknown'}' is not in the YouTube allowlist.",
        )


def parse_ytdlp_metadata(raw_json: str, video_id: str, canonical_url: str) -> VideoMetadata:
    try:
        info = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise SidecarError("MEDIA_UNSUPPORTED", "Failed to parse video metadata from yt-dlp.") from exc

    if info.get("_type") == "playlist":
        raise SidecarError("INVALID_URL", "Playlist URLs are not supported.")

    _validate_resolved_webpage_url(info.get("webpage_url"))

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
    code, stdout, stderr = await _run_subprocess(args, timeout_sec=30.0)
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
    code, _stdout, stderr = await _run_subprocess(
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
        raise SidecarError("MEDIA_UNSUPPORTED", "Download completed without producing a media file.")
    return candidates[0]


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
    audio_sample_rate = (
        int(audio_stream.get("sample_rate") or 0) if audio_stream else 0
    )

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
    code, stdout, stderr = await _run_subprocess(args, timeout_sec=30.0)
    if code != 0:
        err_msg = redact_text(stderr.decode("utf-8", errors="replace").strip())
        raise SidecarError(
            "MEDIA_UNSUPPORTED",
            f"ffprobe failed: {err_msg or 'unable to inspect media'}",
        )
    return parse_ffprobe_output(stdout.decode("utf-8", errors="replace"), file_path)


def needs_transcode(probe: ProbeResult) -> bool:
    """Return True if media must be transcoded to meet Instagram Reel output constraints."""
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
    """Build array-argv ffmpeg transcode command (never crops or pads)."""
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
        # Target ~85 MB total to stay comfortably under 100 MB cap.
        target_total_kbps = int((85 * 1024 * 1024 * 8) / probe.duration_sec / 1000)
        video_kbps = max(500, target_total_kbps - 128)
        args.extend(["-b:v", f"{video_kbps}k", "-maxrate", f"{video_kbps}k", "-bufsize", f"{video_kbps * 2}k"])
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
    """Probe downloaded media and transcode conditionally to dest_dir/reel.mp4."""
    probe = await probe_media(source_path, ffprobe_path)
    reel_path = dest_dir / "reel.mp4"

    if needs_transcode(probe):
        args = build_ffmpeg_transcode_args(source_path, reel_path, probe, ffmpeg_path)
        code, _stdout, stderr = await _run_subprocess(
            args,
            timeout_sec=300.0,
            process_registry=process_registry,
            job_id=job_id,
        )
        if code != 0:
            err_msg = redact_text(stderr.decode("utf-8", errors="replace").strip())
            raise SidecarError(
                "MEDIA_UNSUPPORTED",
                f"ffmpeg transcode failed: {err_msg or 'unknown error'}",
            )
    else:
        # Ensure faststart moov atom placement without re-encoding.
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
        code, _stdout, stderr = await _run_subprocess(
            args,
            timeout_sec=60.0,
            process_registry=process_registry,
            job_id=job_id,
        )
        if code != 0:
            err_msg = redact_text(stderr.decode("utf-8", errors="replace").strip())
            raise SidecarError(
                "MEDIA_UNSUPPORTED",
                f"ffmpeg remux failed: {err_msg or 'unknown error'}",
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
    """Extract a single JPEG cover frame using ffmpeg (no moviepy)."""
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
    code, _stdout, stderr = await _run_subprocess(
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
    return cover_path
