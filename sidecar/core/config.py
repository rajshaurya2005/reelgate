"""Runtime configuration dataclass passed into the sidecar orchestrator."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass
class RuntimeConfig:
    internal_secret: str
    internal_port: int
    mcp_port: int
    vault_callback_url: str
    data_dir: Path
    ffmpeg_path: str
    ffprobe_path: str
    ytdlp_path: str
