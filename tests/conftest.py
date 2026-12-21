from __future__ import annotations

import socket
from pathlib import Path

import pytest

from sidecar.db.store import JobStore
from sidecar.engine.instagram import InstagramEngine, VaultClient
from sidecar.engine.workspace import WorkspaceManager
from sidecar.orchestrator import Orchestrator, RuntimeConfig

REPO_ROOT = Path(__file__).resolve().parents[1]

EXPECTED_TOOLS = {
    "list_accounts",
    "inspect_video",
    "submit_reel",
    "get_job_status",
    "list_jobs",
    "cancel_job",
}


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def make_runtime_config(
    data_dir: Path,
    *,
    internal_secret: str = "internal-test-secret",
    internal_port: int = 51420,
    mcp_port: int = 38471,
    vault_callback_url: str = "http://127.0.0.1:51419",
) -> RuntimeConfig:
    return RuntimeConfig(
        internal_secret=internal_secret,
        internal_port=internal_port,
        mcp_port=mcp_port,
        vault_callback_url=vault_callback_url,
        data_dir=data_dir,
        ffmpeg_path="ffmpeg",
        ffprobe_path="ffprobe",
        ytdlp_path="yt-dlp",
    )


def make_orchestrator(
    data_dir: Path,
    *,
    token: str = "mcp-test-token",
    internal_secret: str = "internal-test-secret",
    transport: object | None = None,
    client_factory: object | None = None,
) -> Orchestrator:
    cfg = make_runtime_config(data_dir, internal_secret=internal_secret)
    store = JobStore(data_dir / "jobs.db")
    ws = WorkspaceManager(data_dir)
    vault = VaultClient(
        cfg.vault_callback_url,
        cfg.internal_secret,
        transport=transport,
    )
    ig = InstagramEngine(vault, client_factory=client_factory)
    orch = Orchestrator(cfg, store, ws, ig)
    orch.set_mcp_token(token)
    return orch


@pytest.fixture
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture
def orch(tmp_path: Path):
    instance = make_orchestrator(tmp_path)
    try:
        yield instance
    finally:
        instance.store.close()
