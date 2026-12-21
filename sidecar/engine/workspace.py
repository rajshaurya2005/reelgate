"""Per-job isolated temp workspaces, strict path containment, sweeper, and process-group control."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import signal
import threading
import time
from pathlib import Path

from sidecar.security import SidecarError

logger = logging.getLogger("sidecar.workspace")

_SAFE_JOB_DIR_RE = re.compile(r"^job_[A-Za-z0-9_-]{4,64}$")


class WorkspaceManager:
    """Manages isolated <data_dir>/tmp/job_<ulid>/ directories (mode 0700)."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir.resolve()
        self.root = (self.data_dir / "tmp").resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.root.mkdir(parents=True, exist_ok=True)
        self._chmod_safe(self.data_dir, 0o700)
        self._chmod_safe(self.root, 0o700)

    @staticmethod
    def _chmod_safe(path: Path, mode: int) -> None:
        try:
            os.chmod(path, mode)
        except OSError:
            pass

    def validate_job_id(self, job_id: str) -> str:
        if not isinstance(job_id, str) or not _SAFE_JOB_DIR_RE.match(job_id):
            raise SidecarError(
                "INVALID_PATH", f"Unsafe job identifier: {job_id!r}", http_status=400
            )
        return job_id

    def is_within_root(self, candidate: Path) -> bool:
        """Strictly verify candidate resolves inside self.root (and is not self.root itself)."""
        try:
            resolved = candidate.resolve(strict=False)
            return resolved != self.root and resolved.is_relative_to(self.root)
        except (OSError, ValueError):
            return False

    def assert_within_root(self, candidate: Path) -> Path:
        resolved = candidate.resolve(strict=False)
        if resolved == self.root or not resolved.is_relative_to(self.root):
            raise SidecarError(
                "INVALID_PATH",
                "Resolved path escapes workspace root.",
                http_status=400,
            )
        return resolved

    def job_dir(self, job_id: str) -> Path:
        safe_id = self.validate_job_id(job_id)
        return self.assert_within_root(self.root / safe_id)

    def create_job_dir(self, job_id: str) -> Path:
        path = self.job_dir(job_id)
        path.mkdir(parents=True, exist_ok=True)
        self._chmod_safe(path, 0o700)
        return path

    def cleanup_job_dir(self, job_id: str) -> None:
        try:
            path = self.job_dir(job_id)
        except SidecarError:
            logger.warning("Refused cleanup for invalid job_id=%r", job_id)
            return
        if path.is_symlink():
            path.unlink(missing_ok=True)
            return
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)

    def sweep_orphans(
        self,
        active_job_ids: set[str],
        *,
        max_age_sec: float = 86400.0,
    ) -> list[str]:
        """Remove non-active job_* dirs and stale orphaned dirs on startup."""
        removed: list[str] = []
        now = time.time()
        if not self.root.exists():
            return removed
        for entry in list(self.root.iterdir()):
            if not entry.name.startswith("job_"):
                continue
            if entry.is_symlink():
                entry.unlink(missing_ok=True)
                removed.append(entry.name)
                continue
            if not self.is_within_root(entry):
                logger.warning("Skipping path outside workspace root: %s", entry.name)
                continue
            try:
                age_sec = now - entry.stat().st_mtime
            except OSError:
                age_sec = 0.0
            if entry.name not in active_job_ids or age_sec > max_age_sec:
                shutil.rmtree(entry, ignore_errors=True)
                removed.append(entry.name)
        if removed:
            logger.info("Swept %d orphaned workspace directories", len(removed))
        return removed


class ProcessRegistry:
    """Tracks active subprocesses by job_id so cancel_job can SIGKILL the process group."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._procs: dict[str, asyncio.subprocess.Process] = {}

    def register(self, job_id: str, proc: asyncio.subprocess.Process) -> None:
        with self._lock:
            self._procs[job_id] = proc

    def unregister(self, job_id: str, proc: asyncio.subprocess.Process | None = None) -> None:
        with self._lock:
            current = self._procs.get(job_id)
            if current is None:
                return
            if proc is None or current is proc:
                self._procs.pop(job_id, None)

    def kill_job(self, job_id: str) -> bool:
        """Kill the subprocess group for job_id using os.killpg when available."""
        with self._lock:
            proc = self._procs.pop(job_id, None)
        if proc is None or proc.returncode is not None:
            return False
        try:
            if hasattr(os, "killpg") and hasattr(os, "getpgid"):
                pgid = os.getpgid(proc.pid)
                os.killpg(pgid, signal.SIGKILL)
            else:
                proc.kill()
            return True
        except ProcessLookupError:
            return False
        except OSError:
            try:
                proc.kill()
                return True
            except OSError:
                return False

    def kill_all(self) -> int:
        with self._lock:
            job_ids = list(self._procs.keys())
        count = 0
        for job_id in job_ids:
            if self.kill_job(job_id):
                count += 1
        return count
