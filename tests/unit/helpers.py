from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx

from sidecar.engine.media import ProbeResult
from sidecar.orchestrator import Orchestrator
from tests.conftest import make_orchestrator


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

    def login(
        self,
        username: str,
        password: str,
        relogin: bool = False,
        verification_code: str = "",
    ) -> bool:
        self.state["login_calls"] += 1
        if self.state.get("require_2fa") and not verification_code:
            raise TwoFactorRequired("2FA required")
        self._settings = {"session_ok": True, "user": username}
        return True

    def clip_upload(
        self,
        path: Path,
        caption: str,
        thumbnail: Path | None = None,
        **kwargs: Any,
    ) -> Any:
        self.state["active_uploads"] += 1
        self.state["max_concurrent_uploads"] = max(
            self.state["max_concurrent_uploads"],
            self.state["active_uploads"],
        )
        try:
            self.state["upload_events"].append(("start", caption))
            if self.state.get("upload_sleep"):
                time.sleep(self.state["upload_sleep"])
            if self.state.get("raise_rate_limit"):
                raise RateLimitError("Too many requests")
            if self.state.get("raise_2fa_on_upload"):
                self.state["raise_2fa_on_upload"] = False
                raise TwoFactorRequired("2FA during upload")
            self.state["upload_events"].append(("end", caption))
            idx = len(self.state["uploaded"]) + 1
            self.state["uploaded"].append(
                (str(path), caption, str(thumbnail) if thumbnail else None)
            )
            return SimpleNamespace(pk=f"media_{idx}", code=f"CODE{idx}")
        finally:
            self.state["active_uploads"] -= 1


def make_vault_transport() -> httpx.MockTransport:
    session_store: dict[str, tuple[str | None, int]] = {
        "acc_01": (None, 1),
        "acc_02": (None, 1),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/vault/mcp-token":
            return httpx.Response(200, json={"mcp_token": "tok-test-abc"})
        if request.url.path == "/vault/lease":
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
            aid = request.url.path.rsplit("/", 1)[-1]
            body = json.loads(request.content)
            _cur_sess, cur_ver = session_store.get(aid, (None, 1))
            if body["expected_version"] != cur_ver:
                return httpx.Response(409, json={"error": "version_mismatch"})
            session_store[aid] = (body["ig_session_json"], cur_ver + 1)
            return httpx.Response(200, json={"version": cur_ver + 1})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def setup_ig_orchestrator(
    tmp_path: Path,
    ig_state: dict[str, Any] | None = None,
) -> tuple[Orchestrator, dict[str, Any]]:
    state = ig_state or {
        "login_calls": 0,
        "active_uploads": 0,
        "max_concurrent_uploads": 0,
        "upload_events": [],
        "uploaded": [],
    }
    orch = make_orchestrator(
        tmp_path,
        token="tok-test-abc",
        internal_secret="internal-secret-123",
        transport=make_vault_transport(),
        client_factory=lambda: FakeIGClient(state),
    )
    return orch, state


def fake_probe() -> ProbeResult:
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
