"""Sidecar entrypoint: stdin JSON bootstrap, EOF watchdog, dual loopback servers."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import threading
from pathlib import Path

import uvicorn

from sidecar.db.store import JobStore
from sidecar.engine.instagram import InstagramEngine, VaultClient
from sidecar.engine.workspace import WorkspaceManager
from sidecar.internal_api import create_internal_app
from sidecar.mcp_server import create_mcp_asgi_app
from sidecar.orchestrator import Orchestrator, RuntimeConfig, SSELogHandler
from sidecar.security import SECRET_REGISTRY, RedactingFilter

logger = logging.getLogger("sidecar.main")

REQUIRED_BOOTSTRAP_KEYS = (
    "internal_secret",
    "internal_port",
    "mcp_port",
    "vault_callback_url",
    "data_dir",
    "ffmpeg_path",
    "ffprobe_path",
    "ytdlp_path",
)


def parse_bootstrap_line(line: str) -> RuntimeConfig:
    """Parse and validate the single-line stdin JSON bootstrap payload."""
    if not line or not line.strip():
        raise ValueError("Empty stdin bootstrap payload.")
    data = json.loads(line)
    if not isinstance(data, dict):
        raise ValueError("Bootstrap payload must be a JSON object.")
    missing = [k for k in REQUIRED_BOOTSTRAP_KEYS if k not in data]
    if missing:
        raise ValueError(f"Missing required bootstrap fields: {', '.join(missing)}")

    internal_port = int(data["internal_port"])
    mcp_port = int(data["mcp_port"])
    if not (1 <= internal_port <= 65535) or not (1 <= mcp_port <= 65535):
        raise ValueError("Ports must be in range 1..65535.")

    secret = str(data["internal_secret"])
    if not secret:
        raise ValueError("internal_secret must be non-empty.")
    SECRET_REGISTRY.register(secret)

    return RuntimeConfig(
        internal_secret=secret,
        internal_port=internal_port,
        mcp_port=mcp_port,
        vault_callback_url=str(data["vault_callback_url"]).rstrip("/"),
        data_dir=Path(str(data["data_dir"])),
        ffmpeg_path=str(data["ffmpeg_path"]),
        ffprobe_path=str(data["ffprobe_path"]),
        ytdlp_path=str(data["ytdlp_path"]),
    )


def _start_stdin_eof_watchdog() -> threading.Thread:
    """Daemon thread blocked reading stdin; exits immediately on EOF (parent crash/SIGKILL)."""
    stdin_fd = sys.stdin.fileno()

    def _watch() -> None:
        try:
            # Read raw fd directly so interpreter shutdown never deadlocks on BufferedReader's lock.
            while True:
                chunk = os.read(stdin_fd, 1)
                if not chunk:
                    break
        except OSError:
            pass
        os._exit(0)

    thread = threading.Thread(target=_watch, name="stdin-eof-watchdog", daemon=True)
    thread.start()
    return thread


def _configure_logging(orchestrator: Orchestrator | None = None) -> None:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    redactor = RedactingFilter()

    if not root.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        )
        handler.addFilter(redactor)
        root.addHandler(handler)
    else:
        for h in root.handlers:
            h.addFilter(redactor)

    if orchestrator is not None:
        sse_handler = SSELogHandler(orchestrator.events)
        sse_handler.addFilter(redactor)
        root.addHandler(sse_handler)


async def run_sidecar(config: RuntimeConfig) -> None:
    data_dir = config.data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(data_dir, 0o700)
    except OSError:
        pass

    store = JobStore(data_dir / "jobs.db")
    workspace = WorkspaceManager(data_dir)
    vault = VaultClient(config.vault_callback_url, config.internal_secret)
    ig_engine = InstagramEngine(vault)
    orchestrator = Orchestrator(config, store, workspace, ig_engine)
    _configure_logging(orchestrator)

    # Fetch initial MCP Bearer token from Rust vault (memory-only).
    try:
        initial_token = await vault.fetch_mcp_token()
        orchestrator.set_mcp_token(initial_token)
    except Exception as exc:
        logger.error("Failed to fetch initial MCP token from vault: %s", exc)
        store.close()
        raise

    await orchestrator.startup()

    servers: list[uvicorn.Server] = []

    def _trigger_exit() -> None:
        for srv in servers:
            srv.should_exit = True

    mcp_app = create_mcp_asgi_app(orchestrator)
    internal_app = create_internal_app(orchestrator, on_shutdown_request=_trigger_exit)

    # Strictly IPv4 loopback (127.0.0.1) per contract §1.
    mcp_cfg = uvicorn.Config(
        mcp_app,
        host="127.0.0.1",
        port=config.mcp_port,
        log_level="warning",
        access_log=False,
    )
    internal_cfg = uvicorn.Config(
        internal_app,
        host="127.0.0.1",
        port=config.internal_port,
        log_level="warning",
        access_log=False,
    )
    mcp_server = uvicorn.Server(mcp_cfg)
    internal_server = uvicorn.Server(internal_cfg)
    servers.extend([mcp_server, internal_server])

    logger.info(
        "Sidecar starting (mcp=127.0.0.1:%d, internal=127.0.0.1:%d)",
        config.mcp_port,
        config.internal_port,
    )
    try:
        await asyncio.gather(mcp_server.serve(), internal_server.serve())
    finally:
        await orchestrator.shutdown()
        store.close()


def main() -> None:
    _configure_logging()
    line = sys.stdin.readline()
    config = parse_bootstrap_line(line)
    _start_stdin_eof_watchdog()
    try:
        asyncio.run(run_sidecar(config))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
