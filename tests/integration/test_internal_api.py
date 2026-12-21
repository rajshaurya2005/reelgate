from __future__ import annotations

import httpx

from sidecar.internal_api import create_internal_app
from sidecar.orchestrator import Orchestrator


async def test_internal_api_endpoints_and_auth(orch: Orchestrator) -> None:
    app = create_internal_app(orch)
    headers = {"X-Internal-Secret": "internal-test-secret"}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:51420") as client:
        assert (await client.get("/internal/health")).status_code == 401

        r = await client.get("/internal/health", headers=headers)
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

        r_tok = await client.post("/internal/token", headers=headers, json={"mcp_token": "new-tok"})
        assert r_tok.status_code == 200
        assert orch.verify_mcp_token("new-tok") is True
        assert orch.verify_mcp_token("mcp-test-token") is False

        r_create = await client.post(
            "/internal/accounts",
            headers=headers,
            json={
                "account_id": "acc_01JINT",
                "label": "Internal Test",
                "handle": "@int_test",
                "posting_mode": "approval_required",
                "cooldown_minutes": 15,
                "daily_cap": 5,
            },
        )
        assert r_create.status_code == 201
        listed = (await client.get("/internal/accounts", headers=headers)).json()["accounts"]
        assert listed[0]["account_id"] == "acc_01JINT"

        r_patch = await client.patch(
            "/internal/accounts/acc_01JINT",
            headers=headers,
            json={"label": "Renamed", "status": "ready"},
        )
        assert r_patch.status_code == 200
        assert r_patch.json()["account"]["label"] == "Renamed"

        r_del = await client.delete("/internal/accounts/acc_01JINT", headers=headers)
        assert r_del.status_code == 200
        assert r_del.json()["ok"] is True
