from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import httpx
import pytest

from sidecar.mcp_server import create_mcp_asgi_app
from sidecar.security import (
    SECRET_REGISTRY,
    RedactingFilter,
    SidecarError,
    redact_obj,
    redact_text,
    sanitize_caption,
)
from tests.conftest import make_orchestrator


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
    orch = make_orchestrator(
        tmp_path,
        token="tok-initial-12345",
        internal_secret="sec-internal-xyz987",
    )
    app = create_mcp_asgi_app(orch)

    async with app.app.router.lifespan_context(app.app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:38471"
        ) as client:
            r = await client.post(
                "/mcp",
                headers={
                    "Host": "evil.example:38471",
                    "Authorization": "Bearer tok-initial-12345",
                },
                json=_init_payload(),
            )
            assert r.status_code == 403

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

            r = await client.post(
                "/mcp",
                headers={"Host": "127.0.0.1:38471"},
                json=_init_payload(),
            )
            assert r.status_code == 401
            assert r.headers.get("www-authenticate") == "Bearer"

            r = await client.post(
                "/mcp",
                headers={
                    "Host": "127.0.0.1:38471",
                    "Authorization": "Bearer wrong-token",
                },
                json=_init_payload(),
            )
            assert r.status_code == 401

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
    assert obj == {
        "password": "[REDACTED]",
        "nested": {"sessionid": "[REDACTED]", "ok": "visible"},
    }

    record = logging.LogRecord(
        "test", logging.INFO, __file__, 1, "token=%s", ("Bearer xyz999",), None
    )
    flt = RedactingFilter()
    assert flt.filter(record) is True
    assert "xyz999" not in record.getMessage()
