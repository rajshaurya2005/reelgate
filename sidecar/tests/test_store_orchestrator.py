"""Tests for SQLite dedup/concurrency, orchestrator locks, approval gate, cooldown, and 2FA resume."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from sidecar.db.store import JobStore
from sidecar.engine.instagram import InstagramEngine, VaultClient
from sidecar.engine.media import ProbeResult
from sidecar.engine.workspace import WorkspaceManager
from sidecar.orchestrator import Orchestrator, RuntimeConfig
from sidecar.security import SidecarError, utc_now


class TwoFactorRequired(Exception):
    pass


class RateLimitError(Exception):
    pass


class FakeIGClient:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        self.delay_range = [2, 5]
        self._settings: dict[str, Any] = {}

    def set_settings(self, settings: dict[str, Any]) -> bool:
        self._settings = dict(settings)
        return True

    def get_settings(self) -> dict[str, Any]:
        return dict(self._settings or {"session_ok": True})

    def account_info(self) -> Any:
        return SimpleNamespace(username="test_creator")

    def login(self, username: str, password: str, relogin: bool = False, verification_code: str = "") -> bool:
        self.state["login_calls"] += 1
        if self.state.get("require_2fa") and not verification_code:
            raise TwoFactorRequired("2FA required")
        self._settings = {"session_ok": True, "user": username}
        return True

    def clip_upload(self, path: Path, caption: str, thumbnail: Path | None = None, **kwargs: Any) -> Any:
        self.state["active_uploads"] += 1
        self.state["max_concurrent_uploads"] = max(
            self.state["max_concurrent_uploads"], self.state["active_uploads"]
        )
        try:
            self.state["upload_events"].append(("start", caption))
            if self.state.get("upload_sleep"):
                import time

                time.sleep(self.state["upload_sleep"])
            if self.state.get("raise_rate_limit"):
                raise RateLimitError("Too many requests")
            if self.state.get("raise_2fa_on_upload"):
                self.state["raise_2fa_on_upload"] = False
                raise TwoFactorRequired("2FA during upload")
            self.state["upload_events"].append(("end", caption))
            idx = len(self.state["uploaded"]) + 1
            self.state["uploaded"].append((str(path), caption, str(thumbnail) if thumbnail else None))
            return SimpleNamespace(pk=f"media_{idx}", code=f"CODE{idx}")
        finally:
            self.state["active_uploads"] -= 1


def _make_vault_transport() -> httpx.MockTransport:
    session_store: dict[str, tuple[str | None, int]] = {"acc_01": (None, 1), "acc_02": (None, 1)}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/vault/mcp-token":
            return httpx.Response(200, json={"mcp_token": "tok-test-abc"})
        if request.url.path == "/vault/lease":
            import json

            aid = json.loads(request.content)["account_id"]
            sess, ver = session_store.get(aid, (None, 1))
            return httpx.Response(
                200,
                json={
                    "username": f"user_{aid}",
                    "password": "secret-password",
                    "totp_seed": None,
                    "ig_session_json": sess,
                    "version": ver,
                },
            )
        if request.url.path.startswith("/vault/session/"):
            import json

            aid = request.url.path.rsplit("/", 1)[-1]
            body = json.loads(request.content)
            _cur_sess, cur_ver = session_store.get(aid, (None, 1))
            if body["expected_version"] != cur_ver:
                return httpx.Response(409, json={"error": "version_mismatch"})
            session_store[aid] = (body["ig_session_json"], cur_ver + 1)
            return httpx.Response(200, json={"version": cur_ver + 1})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def _setup(tmp_path: Path, ig_state: dict[str, Any] | None = None) -> tuple[Orchestrator, dict[str, Any]]:
    state = ig_state or {
        "login_calls": 0,
        "active_uploads": 0,
        "max_concurrent_uploads": 0,
        "upload_events": [],
        "uploaded": [],
    }
    cfg = RuntimeConfig(
        internal_secret="internal-secret-123",
        internal_port=51420,
        mcp_port=38471,
        vault_callback_url="http://127.0.0.1:51419",
        data_dir=tmp_path,
        ffmpeg_path="ffmpeg",
        ffprobe_path="ffprobe",
        ytdlp_path="yt-dlp",
    )
    store = JobStore(tmp_path / "jobs.db")
    ws = WorkspaceManager(tmp_path)
    vault = VaultClient(cfg.vault_callback_url, cfg.internal_secret, transport=_make_vault_transport())
    ig = InstagramEngine(vault, client_factory=lambda: FakeIGClient(state))
    orch = Orchestrator(cfg, store, ws, ig)
    orch.set_mcp_token("tok-test-abc")
    return orch, state


def _fake_probe() -> ProbeResult:
    return ProbeResult(
        duration_sec=20.0,
        width=1080,
        height=1920,
        video_codec="h264",
        pix_fmt="yuv420p",
        video_profile="high",
        has_audio=True,
        audio_codec="aac",
        audio_sample_rate=48000,
        size_bytes=50000,
        container_ext=".mp4",
        warnings=[],
    )


async def test_10x_concurrent_idempotency_conflict_url_variants_and_force_repost(tmp_path: Path) -> None:
    orch, _state = _setup(tmp_path)
    orch.store.create_account(
        account_id="acc_01",
        label="Main",
        handle="@main",
        posting_mode="auto_post",
        cooldown_minutes=0,
        daily_cap=10,
        status="ready",
    )

    with patch.object(orch, "_schedule_media_job", return_value=None):
        results = await asyncio.gather(
            *[
                orch.submit_reel(
                    account_id="acc_01",
                    youtube_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                    caption="Hello #reels",
                    idempotency_key="idem-key-12345",
                )
                for _ in range(10)
            ]
        )
        job_ids = {r["job_id"] for r in results}
        assert len(job_ids) == 1
        assert sum(1 for r in results if not r["deduplicated"]) == 1
        assert sum(1 for r in results if r["deduplicated"]) == 9

        # Same idempotency_key with changed payload -> IDEMPOTENCY_CONFLICT
        with pytest.raises(SidecarError) as exc:
            await orch.submit_reel(
                account_id="acc_01",
                youtube_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                caption="Different caption",
                idempotency_key="idem-key-12345",
            )
        assert exc.value.code == "IDEMPOTENCY_CONFLICT"

        # URL variants dedup to same canonical video_id
        for idx, variant in enumerate(
            [
                "https://youtu.be/dQw4w9WgXcQ",
                "https://www.youtube.com/shorts/dQw4w9WgXcQ",
                "https://www.youtube.com/watch?v=dQw4w9WgXcQ&si=tracking",
            ]
        ):
            with pytest.raises(SidecarError) as exc:
                await orch.submit_reel(
                    account_id="acc_01",
                    youtube_url=variant,
                    caption="Hello #reels",
                    idempotency_key=f"idem-var-{idx:05d}",
                )
            assert exc.value.code == "DUPLICATE_CONTENT"

        # force_repost=true coexists AND ALWAYS forces approval_required=True even on auto_post account
        forced = await orch.submit_reel(
            account_id="acc_01",
            youtube_url="https://youtu.be/dQw4w9WgXcQ",
            caption="Repost #reels",
            idempotency_key="idem-force-0001",
            force_repost=True,
        )
        assert forced["deduplicated"] is False
        assert forced["approval_required"] is True
        assert forced["job_id"] not in job_ids

    orch.store.close()


async def test_approval_required_flow_and_cleanup(tmp_path: Path) -> None:
    orch, state = _setup(tmp_path)
    orch.store.create_account(
        account_id="acc_01",
        label="Main",
        handle="@main",
        posting_mode="approval_required",
        cooldown_minutes=15,
        daily_cap=5,
        status="ready",
    )

    async def fake_download(_url: str, dest: Path, *_a: Any, **_kw: Any) -> Path:
        src = dest / "source.mp4"
        src.write_bytes(b"video")
        return src

    async def fake_prepare(_src: Path, dest: Path, *_a: Any, **_kw: Any) -> tuple[Path, ProbeResult]:
        reel = dest / "reel.mp4"
        reel.write_bytes(b"reel")
        return reel, _fake_probe()

    async def fake_cover(_vid: Path, cover: Path, *_a: Any, **_kw: Any) -> Path:
        cover.write_bytes(b"jpg")
        return cover

    with (
        patch("sidecar.orchestrator.download_video", side_effect=fake_download),
        patch("sidecar.orchestrator.prepare_reel_media", side_effect=fake_prepare),
        patch("sidecar.orchestrator.extract_cover", side_effect=fake_cover),
    ):
        res = await orch.submit_reel(
            account_id="acc_01",
            youtube_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            caption="Initial #reel",
            idempotency_key="idem-approve-001",
        )
        job_id = res["job_id"]
        assert res["approval_required"] is True

        # Wait until awaiting_approval
        for _ in range(50):
            job = orch.store.get_job(job_id)
            if job and job["status"] == "awaiting_approval":
                break
            await asyncio.sleep(0.02)
        job = orch.store.get_job(job_id)
        assert job is not None
        assert job["status"] == "awaiting_approval"
        assert job["local_video_path"] is not None
        assert Path(job["local_video_path"]).exists()
        assert state["uploaded"] == []

        # Approve with edited caption
        await orch.approve_job(job_id, caption="Edited #reel")
        for _ in range(50):
            job = orch.store.get_job(job_id)
            if job and job["status"] == "succeeded":
                break
            await asyncio.sleep(0.02)
        job = orch.store.get_job(job_id)
        assert job is not None
        assert job["status"] == "succeeded"
        assert job["ig_media_id"] == "media_1"
        assert state["uploaded"][0][1] == "Edited #reel"
        # Temp dir cleaned up
        assert not orch.workspace.job_dir(job_id).exists()

        # Cooldown active -> second submission returns RATE_LIMITED
        with pytest.raises(SidecarError) as exc:
            await orch.submit_reel(
                account_id="acc_01",
                youtube_url="https://www.youtube.com/watch?v=AAAAAAAAAAA",
                caption="Second #reel",
                idempotency_key="idem-cooldown-01",
            )
        assert exc.value.code == "RATE_LIMITED"
        assert exc.value.retry_after_sec is not None and exc.value.retry_after_sec > 0

        # Cannot cancel succeeded job
        with pytest.raises(SidecarError) as exc:
            await orch.cancel_job(job_id)
        assert exc.value.code == "JOB_NOT_CANCELLABLE"

    orch.store.close()


async def test_serial_per_account_lock_and_parallel_temp_dirs(tmp_path: Path) -> None:
    orch, state = _setup(tmp_path)
    state["upload_sleep"] = 0.08
    orch.store.create_account(
        account_id="acc_01",
        label="Main",
        handle="@main",
        posting_mode="auto_post",
        cooldown_minutes=0,
        daily_cap=10,
        status="ready",
    )
    created_dirs: list[Path] = []

    async def fake_download(_url: str, dest: Path, *_a: Any, **_kw: Any) -> Path:
        created_dirs.append(dest)
        await asyncio.sleep(0.02)
        src = dest / "source.mp4"
        src.write_bytes(b"video")
        return src

    async def fake_prepare(_src: Path, dest: Path, *_a: Any, **_kw: Any) -> tuple[Path, ProbeResult]:
        reel = dest / "reel.mp4"
        reel.write_bytes(b"reel")
        return reel, _fake_probe()

    async def fake_cover(_vid: Path, cover: Path, *_a: Any, **_kw: Any) -> Path:
        cover.write_bytes(b"jpg")
        return cover

    with (
        patch("sidecar.orchestrator.download_video", side_effect=fake_download),
        patch("sidecar.orchestrator.prepare_reel_media", side_effect=fake_prepare),
        patch("sidecar.orchestrator.extract_cover", side_effect=fake_cover),
    ):
        r1 = await orch.submit_reel(
            account_id="acc_01",
            youtube_url="https://www.youtube.com/watch?v=11111111111",
            caption="First",
            idempotency_key="idem-serial-0001",
        )
        r2 = await orch.submit_reel(
            account_id="acc_01",
            youtube_url="https://www.youtube.com/watch?v=22222222222",
            caption="Second",
            idempotency_key="idem-serial-0002",
        )
        for _ in range(100):
            j1 = orch.store.get_job(r1["job_id"])
            j2 = orch.store.get_job(r2["job_id"])
            if j1 and j2 and j1["status"] == "succeeded" and j2["status"] == "succeeded":
                break
            await asyncio.sleep(0.03)

    assert len(set(created_dirs)) == 2
    assert state["max_concurrent_uploads"] == 1
    assert not orch.workspace.job_dir(r1["job_id"]).exists()
    assert not orch.workspace.job_dir(r2["job_id"]).exists()
    orch.store.close()


async def test_circuit_breaker_rate_limit_and_2fa_challenge_resume(tmp_path: Path) -> None:
    # 1. Rate-limit circuit breaker
    orch, state = _setup(tmp_path)
    state["raise_rate_limit"] = True
    orch.store.create_account(
        account_id="acc_01",
        label="Main",
        handle="@main",
        posting_mode="auto_post",
        cooldown_minutes=0,
        daily_cap=5,
        status="ready",
    )
    job, _ = orch.store.create_or_dedup_job(
        account_id="acc_01",
        idempotency_key="idem-rl-00001",
        video_id="aaaaaaaaaaa",
        canonical_url="https://www.youtube.com/watch?v=aaaaaaaaaaa",
        caption="Rate limited",
        cover_timestamp_sec=None,
        force_repost=False,
        approval_required=False,
    )
    job_dir = orch.workspace.create_job_dir(job["job_id"])
    reel = job_dir / "reel.mp4"
    reel.write_bytes(b"reel")
    orch.store.update_job(job["job_id"], local_video_path=str(reel))
    await orch._run_upload(job["job_id"])
    updated_job = orch.store.get_job(job["job_id"])
    updated_acc = orch.store.get_account("acc_01")
    assert updated_job is not None and updated_job["error_code"] == "RATE_LIMITED"
    assert updated_acc is not None and updated_acc["status"] == "rate_limited"
    assert updated_acc["cooldown_until"] is not None

    # 2. 2FA challenge pauses and resumes cleanly once resolved
    state["raise_rate_limit"] = False
    state["raise_2fa_on_upload"] = True
    orch.store.update_account("acc_01", status="ready")
    job2, _ = orch.store.create_or_dedup_job(
        account_id="acc_01",
        idempotency_key="idem-2fa-0001",
        video_id="bbbbbbbbbbb",
        canonical_url="https://www.youtube.com/watch?v=bbbbbbbbbbb",
        caption="Needs 2FA",
        cover_timestamp_sec=None,
        force_repost=False,
        approval_required=False,
    )
    job2_dir = orch.workspace.create_job_dir(job2["job_id"])
    reel2 = job2_dir / "reel.mp4"
    reel2.write_bytes(b"reel2")
    orch.store.update_job(job2["job_id"], local_video_path=str(reel2))
    await orch._run_upload(job2["job_id"])
    paused = orch.store.get_job(job2["job_id"])
    assert paused is not None
    assert paused["status"] == "awaiting_approval"
    assert paused["error_code"] == "IG_CHALLENGE_REQUIRED"
    assert reel2.exists()  # Kept on disk for resume!

    res = await orch.resolve_challenge("acc_01", code="123456")
    assert res.ok is True and res.status == "ready"
    for _ in range(50):
        j = orch.store.get_job(job2["job_id"])
        if j and j["status"] == "succeeded":
            break
        await asyncio.sleep(0.02)
    final_job = orch.store.get_job(job2["job_id"])
    assert final_job is not None and final_job["status"] == "succeeded"
    assert not reel2.exists()

    # Check startup crash reconciliation
    job3, _ = orch.store.create_or_dedup_job(
        account_id="acc_01",
        idempotency_key="idem-crash-01",
        video_id="ccccccccccc",
        canonical_url="https://www.youtube.com/watch?v=ccccccccccc",
        caption="Crashed",
        cover_timestamp_sec=None,
        force_repost=False,
        approval_required=True,
    )
    orch.store.update_job(job3["job_id"], status="transcoding")
    with patch("sidecar.orchestrator.get_binary_version", new=AsyncMock(return_value="1.0")):
        await orch.startup()
    crashed = orch.store.get_job(job3["job_id"])
    assert crashed is not None
    assert crashed["status"] == "failed"
    assert crashed["error_code"] == "INTERRUPTED_BY_RESTART"

    # Suppress unused warning if utc_now/timedelta imported for future tests
    assert utc_now() < utc_now() + timedelta(seconds=1)
    orch.store.close()
