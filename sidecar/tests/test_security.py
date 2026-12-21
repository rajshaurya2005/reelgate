"""Security tests: Host/Origin/Bearer/Protocol-Version, token rotation, caption & redaction."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import httpx
import pytest

from sidecar.db.store import JobStore
from sidecar.engine.instagram import InstagramEngine, VaultClient
from sidecar.engine.workspace import WorkspaceManager
from sidecar.mcp_server import create_mcp_asgi_app
from sidecar.orchestrator import Orchestrator, RuntimeConfig
from sidecar.security import (
    SECRET_REGISTRY,
    RedactingFilter,
    SidecarError,
    redact_obj,
    redact_text,
    sanitize_caption,
)


def _make_orchestrator(tmp_path: Path, token: str = "tok-initial-12345") -> Orchestrator:
    cfg = RuntimeConfig(
        internal_secret="sec-internal-xyz987",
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
    vault = VaultClient(cfg.vault_callback_url, cfg.internal_secret)
    ig = InstagramEngine(vault)
    orch = Orchestrator(cfg, store, ws, ig)
    orch.set_mcp_token(token)
    return orch


def _init_payload() -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "1.0"},
        },
    }


async def test_mcp_auth_host_origin_protocol_version_and_rotation(tmp_path: Path) -> None:
    orch = _make_orchestrator(tmp_path, token="tok-initial-12345")
    app = create_mcp_asgi_app(orch)

    async with app.app.router.lifespan_context(app.app):  # type: ignore[attr-defined]
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:38471") as client:
            # 1. Invalid Host -> 403
            r = await client.post(
                "/mcp",
                headers={"Host": "evil.example:38471", "Authorization": "Bearer tok-initial-12345"},
                json=_init_payload(),
            )
            assert r.status_code == 403

            # 2. Any Origin header -> 403
            r = await client.post(
                "/mcp",
                headers={
                    "Host": "127.0.0.1:38471",
                    "Origin": "https://evil.example",
                    "Authorization": "Bearer tok-initial-12345",
                },
                json=_init_payload(),
            )
            assert r.status_code == 403

            # 3. Missing Bearer -> 401 with WWW-Authenticate
            r = await client.post(
                "/mcp",
                headers={"Host": "127.0.0.1:38471"},
                json=_init_payload(),
            )
            assert r.status_code == 401
            assert r.headers.get("www-authenticate") == "Bearer"

            # 4. Wrong Bearer -> 401
            r = await client.post(
                "/mcp",
                headers={"Host": "127.0.0.1:38471", "Authorization": "Bearer wrong-token"},
                json=_init_payload(),
            )
            assert r.status_code == 401

            # 5. Unsupported MCP-Protocol-Version -> 400
            r = await client.post(
                "/mcp",
                headers={
                    "Host": "127.0.0.1:38471",
                    "Authorization": "Bearer tok-initial-12345",
                    "MCP-Protocol-Version": "2099-01-01",
                },
                json=_init_payload(),
            )
            assert r.status_code == 400

            # 6. Valid request -> 200
            r = await client.post(
                "/mcp",
                headers={
                    "Host": "127.0.0.1:38471",
                    "Authorization": "Bearer tok-initial-12345",
                    "Accept": "application/json, text/event-stream",
                    "MCP-Protocol-Version": "2025-06-18",
                },
                json=_init_payload(),
            )
            assert r.status_code == 200

            # 7. localhost:<port> host allowed
            r = await client.post(
                "/mcp",
                headers={
                    "Host": "localhost:38471",
                    "Authorization": "Bearer tok-initial-12345",
                    "Accept": "application/json, text/event-stream",
                    "MCP-Protocol-Version": "2025-03-26",
                },
                json=_init_payload(),
            )
            assert r.status_code == 200

            # 8. Mid-session token rotation immediately revokes old token
            orch.set_mcp_token("tok-rotated-99999")
            r_old = await client.post(
                "/mcp",
                headers={
                    "Host": "127.0.0.1:38471",
                    "Authorization": "Bearer tok-initial-12345",
                    "Accept": "application/json, text/event-stream",
                },
                json=_init_payload(),
            )
            assert r_old.status_code == 401
            r_new = await client.post(
                "/mcp",
                headers={
                    "Host": "127.0.0.1:38471",
                    "Authorization": "Bearer tok-rotated-99999",
                    "Accept": "application/json, text/event-stream",
                },
                json=_init_payload(),
            )
            assert r_new.status_code == 200

    orch.store.close()


def test_caption_sanitization() -> None:
    assert sanitize_caption("Hello\x00world\x07!\nLine2 #reels") == "Helloworld!\nLine2 #reels"
    assert sanitize_caption("  trimmed\r\nline  ") == "trimmed\nline"

    with pytest.raises(SidecarError) as exc:
        sanitize_caption("\x00\x01   ")
    assert exc.value.code == "CAPTION_INVALID"

    with pytest.raises(SidecarError) as exc:
        sanitize_caption("a" * 2201)
    assert exc.value.code == "CAPTION_INVALID"

    too_many_tags = " ".join(f"#tag{i}" for i in range(31))
    with pytest.raises(SidecarError) as exc:
        sanitize_caption(too_many_tags)
    assert exc.value.code == "CAPTION_INVALID"

    exactly_30 = " ".join(f"#tag{i}" for i in range(30))
    assert sanitize_caption(exactly_30) == exactly_30


def test_redaction_and_logging_filter() -> None:
    SECRET_REGISTRY.register("super-secret-pw-123")
    sample = (
        "Authorization: Bearer abc.def.ghi "
        "X-Internal-Secret: mysecret123 "
        "sessionid=987654%3Aabcd "
        'authorization_data={"ds_user_id":"42","sessionid":"xyz"} '
        "totp_seed=JBSWY3DPEHPK3PXP "
        "bare=super-secret-pw-123"
    )
    redacted = redact_text(sample)
    for forbidden in (
        "abc.def.ghi",
        "mysecret123",
        "987654%3Aabcd",
        "JBSWY3DPEHPK3PXP",
        "super-secret-pw-123",
    ):
        assert forbidden not in redacted
    assert "[REDACTED]" in redacted

    obj = redact_obj({"password": "p1", "nested": {"sessionid": "s1", "ok": "visible"}})
    assert obj == {"password": "[REDACTED]", "nested": {"sessionid": "[REDACTED]", "ok": "visible"}}

    record = logging.LogRecord("test", logging.INFO, __file__, 1, "token=%s", ("Bearer xyz999",), None)
    flt = RedactingFilter()
    assert flt.filter(record) is True
    assert "xyz999" not in record.getMessage()
