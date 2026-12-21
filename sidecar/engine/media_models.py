"""Media metadata and probe result dataclasses."""

from __future__ import annotations

from dataclasses import dataclass, field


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
