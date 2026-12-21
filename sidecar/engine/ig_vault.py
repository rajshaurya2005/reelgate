"""Loopback HTTP client for the Rust Vault Callback API."""

from __future__ import annotations

import httpx

from sidecar.engine.ig_models import VaultLease
from sidecar.security import SECRET_REGISTRY, SidecarError


class VaultClient:
    def __init__(
        self,
        base_url: str,
        internal_secret: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._secret = internal_secret
        self._transport = transport

    def _headers(self) -> dict[str, str]:
        return {"X-Internal-Secret": self._secret}

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            headers=self._headers(),
            timeout=10.0,
            transport=self._transport,
        )

    async def fetch_mcp_token(self) -> str:
        async with self._client() as client:
            resp = await client.get("/vault/mcp-token")
        if resp.status_code != 200:
            raise SidecarError(
                "VAULT_ERROR",
                f"Failed to fetch MCP token from vault (HTTP {resp.status_code}).",
                http_status=502,
            )
        token = str(resp.json().get("mcp_token") or "")
        if not token:
            raise SidecarError("VAULT_ERROR", "Vault returned an empty mcp_token.", http_status=502)
        SECRET_REGISTRY.register(token)
        return token

    async def lease_credentials(self, account_id: str) -> VaultLease:
        async with self._client() as client:
            resp = await client.post("/vault/lease", json={"account_id": account_id})
        if resp.status_code == 404:
            raise SidecarError(
                "ACCOUNT_NOT_FOUND",
                f"Credentials for account {account_id} not found in vault.",
                http_status=404,
            )
        if resp.status_code != 200:
            raise SidecarError(
                "VAULT_ERROR",
                f"Vault lease failed (HTTP {resp.status_code}).",
                http_status=502,
            )
        data = resp.json()
        lease = VaultLease(
            account_id=account_id,
            username=str(data.get("username") or ""),
            password=str(data.get("password") or ""),
            totp_seed=data.get("totp_seed") or None,
            ig_session_json=data.get("ig_session_json") or None,
            version=int(data.get("version") or 0),
        )
        lease.register_secrets()
        return lease

    async def save_session(
        self, account_id: str, ig_session_json: str, expected_version: int
    ) -> int:
        SECRET_REGISTRY.register(ig_session_json)
        async with self._client() as client:
            resp = await client.put(
                f"/vault/session/{account_id}",
                json={
                    "ig_session_json": ig_session_json,
                    "expected_version": expected_version,
                },
            )
            if resp.status_code == 409:
                lease_resp = await client.post("/vault/lease", json={"account_id": account_id})
                if lease_resp.status_code != 200:
                    raise SidecarError(
                        "VAULT_ERROR",
                        f"Vault re-lease after 409 failed (HTTP {lease_resp.status_code}).",
                        http_status=502,
                    )
                new_expected = int(lease_resp.json().get("version") or 0)
                resp = await client.put(
                    f"/vault/session/{account_id}",
                    json={
                        "ig_session_json": ig_session_json,
                        "expected_version": new_expected,
                    },
                )
        if resp.status_code != 200:
            raise SidecarError(
                "VAULT_ERROR",
                f"Failed to persist session in vault (HTTP {resp.status_code}).",
                http_status=502,
            )
        return int(resp.json().get("version") or expected_version + 1)
