"""Strict YouTube URL validation, canonicalization, and Reel compatibility rules."""

from __future__ import annotations

import ipaddress
import math
import re
from urllib.parse import parse_qs, urlsplit

from sidecar.security import SidecarError

ALLOWED_YOUTUBE_HOSTS = frozenset({"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"})
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")

MIN_DURATION_SEC = 3.0
MAX_DURATION_SEC = 180.0
MAX_OUTPUT_WIDTH = 1080
MAX_OUTPUT_HEIGHT = 1920
MAX_OUTPUT_BYTES = 100 * 1024 * 1024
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
    elif path in ("/watch", "/watch/"):
        query = parse_qs(parsed.query, keep_blank_values=False)
        v_vals = query.get("v")
        if v_vals:
            video_id = v_vals[0]
        else:
            raise SidecarError("INVALID_URL", "YouTube watch URL is missing a valid 'v' video ID.")
    elif len(segments) == 2 and segments[0] == "shorts":
        video_id = segments[1]
    elif segments and segments[0] == "playlist":
        raise SidecarError(
            "INVALID_URL", "Playlist URLs without a single video ID are not allowed."
        )
    else:
        raise SidecarError(
            "INVALID_URL",
            "Unsupported YouTube URL format. Use /watch?v=<id>, /shorts/<id>, or youtu.be/<id>.",
        )

    if not video_id or not VIDEO_ID_RE.match(video_id):
        raise SidecarError("INVALID_URL", "YouTube video ID must match ^[A-Za-z0-9_-]{11}$.")

    return video_id, f"https://www.youtube.com/watch?v={video_id}"


def validate_resolved_webpage_url(webpage_url: str | None) -> None:
    if not webpage_url:
        return
    parsed = urlsplit(webpage_url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https" or host not in ALLOWED_YOUTUBE_HOSTS:
        raise SidecarError(
            "INVALID_URL",
            f"Redirect target host '{host or 'unknown'}' is not in the YouTube allowlist.",
        )


def format_aspect_ratio(width: int, height: int) -> str:
    if width <= 0 or height <= 0:
        return "0:0"
    divisor = math.gcd(width, height)
    return f"{width // divisor}:{height // divisor}"


def evaluate_reel_compatibility(
    duration_sec: float,
    width: int,
    height: int,
    *,
    skip_duration_check: bool = False,
) -> tuple[bool, list[str]]:
    warnings: list[str] = []
    compatible = True

    if not skip_duration_check:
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
