"""Subprocess execution helper using array-argv and isolated process groups."""

from __future__ import annotations

import asyncio
import os
from typing import Any

from sidecar.engine.workspace import ProcessRegistry
from sidecar.security import SidecarError


async def run_subprocess(
    args: list[str],
    *,
    timeout_sec: float = 180.0,
    process_registry: ProcessRegistry | None = None,
    job_id: str | None = None,
) -> tuple[int, bytes, bytes]:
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
        code, stdout, stderr = await run_subprocess([binary_path, flag], timeout_sec=5.0)
        if code != 0:
            return None
        text = (stdout or stderr).decode("utf-8", errors="replace").strip()
        return text.splitlines()[0].strip() if text else None
    except Exception:
        return None
