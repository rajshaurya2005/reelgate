"""Instagram upload engine (instagrapi) and Rust Vault Callback API client."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pyotp

from sidecar.security import (
    SECRET_REGISTRY,
    SidecarError,
    new_id,
    redact_text,
    utc_now,
)

logger = logging.getLogger("sidecar.instagram")


@dataclass
class VaultLease:
    account_id: str
    username: str
    password: str
    totp_seed: str | None
    ig_session_json: str | None
    version: int

    def register_secrets(self) -> None:
        SECRET_REGISTRY.register(self.password)
        SECRET_REGISTRY.register(self.totp_seed)
        SECRET_REGISTRY.register(self.ig_session_json)


class VaultClient:
    """Loopback client for Rust's Vault Callback API (X-Internal-Secret protected)."""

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
                # Contract §4: on version mismatch, re-lease and retry once.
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


@dataclass
class ChallengeInfo:
    challenge_id: str
    account_id: str
    challenge_type: str  # totp | sms | email | checkpoint_url | unknown
    message: str
    expires_at: str

    def to_event_payload(self) -> dict[str, Any]:
        return {
            "challenge_id": self.challenge_id,
            "account_id": self.account_id,
            "challenge_type": self.challenge_type,
            "message": redact_text(self.message),
            "expires_at": self.expires_at,
        }


@dataclass
class UploadResult:
    media_id: str
    permalink: str | None


@dataclass
class LoginResult:
    ok: bool
    status: str  # ready | challenge_required | needs_auth
    handle: str | None = None
    challenge: ChallengeInfo | None = None
    error: str | None = None


def _default_client_factory() -> Any:
    from instagrapi import Client

    client = Client()
    client.delay_range = [2, 5]
    return client


def _exception_names(exc: BaseException) -> set[str]:
    return {cls.__name__ for cls in type(exc).__mro__}


def _is_login_required(exc: BaseException) -> bool:
    return bool(_exception_names(exc) & {"LoginRequired", "ClientLoginRequired"})


def _is_two_factor_required(exc: BaseException) -> bool:
    return "TwoFactorRequired" in _exception_names(exc)


def _is_challenge_required(exc: BaseException) -> bool:
    return bool(_exception_names(exc) & {"ChallengeRequired", "CaptchaChallengeRequired", "ChallengeError"})


def _is_rate_limited(exc: BaseException) -> bool:
    return bool(_exception_names(exc) & {"RateLimitError", "ClientThrottledError", "FeedbackRequired"})


def _build_challenge_info(account_id: str, challenge_type: str, message: str) -> ChallengeInfo:
    expires = (utc_now() + timedelta(minutes=10)).isoformat(timespec="seconds").replace("+00:00", "Z")
    return ChallengeInfo(
        challenge_id=new_id("chg"),
        account_id=account_id,
        challenge_type=challenge_type,
        message=redact_text(message),
        expires_at=expires,
    )


def _make_permalink(media: Any) -> str | None:
    code = getattr(media, "code", None)
    if code:
        return f"https://www.instagram.com/reel/{code}/"
    if isinstance(media, dict) and media.get("code"):
        return f"https://www.instagram.com/reel/{media['code']}/"
    return None


def _make_media_id(media: Any) -> str:
    for attr in ("pk", "id"):
        val = getattr(media, attr, None)
        if val:
            return str(val)
    if isinstance(media, dict):
        for key in ("pk", "id"):
            if media.get(key):
                return str(media[key])
    return ""


class InstagramEngine:
    """Session-cached instagrapi engine backed by VaultClient (zero disk secrets)."""

    def __init__(
        self,
        vault: VaultClient,
        *,
        client_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.vault = vault
        self._client_factory = client_factory or _default_client_factory
        # In-memory clients only used while a 2FA/challenge resolution is pending.
        self._pending_clients: dict[str, tuple[Any, VaultLease, ChallengeInfo]] = {}

    def get_pending_challenge(self, account_id: str) -> ChallengeInfo | None:
        entry = self._pending_clients.get(account_id)
        return entry[2] if entry is not None else None

    def clear_pending_challenge(self, account_id: str) -> None:
        self._pending_clients.pop(account_id, None)

    def _serialize_settings(self, client: Any) -> str | None:
        try:
            settings = client.get_settings()
            if settings:
                return json.dumps(settings, separators=(",", ":"))
        except Exception:
            logger.debug("Could not serialize Instagram client settings")
        return None

    def _load_settings_sync(self, client: Any, session_json: str | None) -> bool:
        if not session_json:
            return False
        try:
            settings = json.loads(session_json)
            if isinstance(settings, dict) and settings:
                client.set_settings(settings)
                return True
        except Exception:
            logger.warning("Failed to load cached Instagram session JSON; will re-authenticate.")
        return False

    def _authenticate_sync(
        self,
        lease: VaultLease,
        *,
        force_full_login: bool = False,
        verification_code: str = "",
    ) -> tuple[Any, str | None, str | None]:
        """Return (client, handle, refreshed_session_json_or_none)."""
        client = self._client_factory()
        if hasattr(client, "delay_range"):
            client.delay_range = [2, 5]

        loaded = self._load_settings_sync(client, lease.ig_session_json)
        handle: str | None = None

        if loaded and not force_full_login:
            try:
                info = client.account_info()
                username = getattr(info, "username", None)
                handle = f"@{username}" if username else f"@{lease.username}"
                # Session is still valid; avoid full login.
                refreshed = self._serialize_settings(client)
                changed = refreshed if refreshed and refreshed != lease.ig_session_json else None
                return client, handle, changed
            except Exception as exc:
                if not _is_login_required(exc):
                    raise
                logger.info("Cached session expired for %s; performing full login.", lease.account_id)

        code = verification_code
        try:
            client.login(
                lease.username,
                lease.password,
                verification_code=code,
            )
        except Exception as exc:
            if _is_two_factor_required(exc) and lease.totp_seed and not code:
                totp_code = pyotp.TOTP(lease.totp_seed).now()
                SECRET_REGISTRY.register(totp_code)
                client.login(
                    lease.username,
                    lease.password,
                    verification_code=totp_code,
                )
            else:
                raise

        try:
            info = client.account_info()
            username = getattr(info, "username", None)
            handle = f"@{username}" if username else f"@{lease.username}"
        except Exception:
            handle = f"@{lease.username}"

        refreshed = self._serialize_settings(client)
        changed = refreshed if refreshed and refreshed != lease.ig_session_json else None
        return client, handle, changed

    async def test_login(self, account_id: str) -> LoginResult:
        lease = await self.vault.lease_credentials(account_id)
        try:
            client, handle, refreshed = await asyncio.to_thread(self._authenticate_sync, lease)
        except Exception as exc:
            return self._handle_auth_exception(account_id, lease, exc)

        self.clear_pending_challenge(account_id)
        if refreshed:
            await self.vault.save_session(account_id, refreshed, lease.version)
        return LoginResult(ok=True, status="ready", handle=handle)

    def _handle_auth_exception(
        self, account_id: str, lease: VaultLease, exc: BaseException
    ) -> LoginResult:
        msg = redact_text(str(exc))
        if _is_two_factor_required(exc):
            challenge = _build_challenge_info(
                account_id,
                "totp",
                "Instagram requested a two-factor verification code.",
            )
            client = self._client_factory()
            self._pending_clients[account_id] = (client, lease, challenge)
            return LoginResult(ok=False, status="challenge_required", challenge=challenge, error=msg)
        if _is_challenge_required(exc):
            ctype = "checkpoint_url" if "checkpoint" in msg.lower() else "unknown"
            challenge = _build_challenge_info(
                account_id,
                ctype,
                f"Instagram requested account verification: {msg}",
            )
            client = self._client_factory()
            self._pending_clients[account_id] = (client, lease, challenge)
            return LoginResult(ok=False, status="challenge_required", challenge=challenge, error=msg)
        return LoginResult(ok=False, status="needs_auth", error=msg or "Authentication failed.")

    async def resolve_challenge(
        self,
        account_id: str,
        *,
        code: str | None = None,
        action: str | None = None,
    ) -> LoginResult:
        if action == "cancel":
            self.clear_pending_challenge(account_id)
            return LoginResult(ok=False, status="needs_auth", error="Challenge cancelled by user.")

        pending = self._pending_clients.get(account_id)
        lease = pending[1] if pending is not None else await self.vault.lease_credentials(account_id)
        challenge = pending[2] if pending is not None else None

        if action == "resend":
            info = challenge or _build_challenge_info(
                account_id,
                "sms",
                "Verification code resend requested.",
            )
            return LoginResult(ok=True, status="challenge_required", challenge=info)

        try:
            client, handle, refreshed = await asyncio.to_thread(
                self._authenticate_sync,
                lease,
                force_full_login=True,
                verification_code=(code or "").strip(),
            )
        except Exception as exc:
            return self._handle_auth_exception(account_id, lease, exc)

        self.clear_pending_challenge(account_id)
        if refreshed:
            await self.vault.save_session(account_id, refreshed, lease.version)
        return LoginResult(ok=True, status="ready", handle=handle)

    async def upload_reel(
        self,
        account_id: str,
        video_path: Path,
        caption: str,
        cover_path: Path | None = None,
    ) -> tuple[UploadResult, ChallengeInfo | None]:
        """Upload a Reel via instagrapi clip_upload(thumbnail=cover.jpg).

        Returns (UploadResult, None) on success or raises SidecarError.
        For challenge/2FA errors, stores pending state and raises IG_CHALLENGE_REQUIRED
        with ChallengeInfo attached via error.details["challenge"].
        """
        lease = await self.vault.lease_credentials(account_id)
        try:
            client, _handle, refreshed = await asyncio.to_thread(self._authenticate_sync, lease)
        except Exception as exc:
            if _is_two_factor_required(exc):
                challenge = _build_challenge_info(
                    account_id,
                    "totp",
                    "Instagram requested a two-factor verification code.",
                )
                self._pending_clients[account_id] = (self._client_factory(), lease, challenge)
                raise SidecarError(
                    "IG_CHALLENGE_REQUIRED",
                    challenge.message,
                    details={"challenge": challenge.to_event_payload()},
                    http_status=409,
                ) from exc
            if _is_challenge_required(exc):
                msg = redact_text(str(exc))
                ctype = "checkpoint_url" if "checkpoint" in msg.lower() else "unknown"
                challenge = _build_challenge_info(
                    account_id,
                    ctype,
                    f"Instagram requested account verification: {msg}",
                )
                self._pending_clients[account_id] = (self._client_factory(), lease, challenge)
                raise SidecarError(
                    "IG_CHALLENGE_REQUIRED",
                    challenge.message,
                    details={"challenge": challenge.to_event_payload()},
                    http_status=409,
                ) from exc
            if _is_rate_limited(exc):
                raise SidecarError(
                    "RATE_LIMITED",
                    "Instagram rate-limited this account. Cooling down.",
                    retry_after_sec=900,
                    http_status=429,
                ) from exc
            raise SidecarError(
                "IG_UPLOAD_FAILED",
                redact_text(str(exc)) or "Instagram login failed.",
                http_status=502,
            ) from exc

        if refreshed:
            lease.version = await self.vault.save_session(account_id, refreshed, lease.version)
            lease.ig_session_json = refreshed

        def _do_upload() -> Any:
            kwargs: dict[str, Any] = {}
            if cover_path is not None and cover_path.exists():
                kwargs["thumbnail"] = cover_path
            return client.clip_upload(video_path, caption, **kwargs)

        try:
            media = await asyncio.to_thread(_do_upload)
        except Exception as exc:
            if _is_login_required(exc):
                # Retry once with full login.
                try:
                    client, _handle, refreshed2 = await asyncio.to_thread(
                        self._authenticate_sync, lease, force_full_login=True
                    )
                    if refreshed2:
                        await self.vault.save_session(account_id, refreshed2, lease.version)
                    media = await asyncio.to_thread(_do_upload)
                except Exception as retry_exc:
                    exc = retry_exc
                else:
                    return UploadResult(
                        media_id=_make_media_id(media),
                        permalink=_make_permalink(media),
                    ), None

            if _is_two_factor_required(exc) or _is_challenge_required(exc):
                ctype = "totp" if _is_two_factor_required(exc) else "unknown"
                challenge = _build_challenge_info(
                    account_id,
                    ctype,
                    redact_text(str(exc)) or "Instagram requested verification.",
                )
                self._pending_clients[account_id] = (client, lease, challenge)
                raise SidecarError(
                    "IG_CHALLENGE_REQUIRED",
                    challenge.message,
                    details={"challenge": challenge.to_event_payload()},
                    http_status=409,
                ) from exc
            if _is_rate_limited(exc):
                raise SidecarError(
                    "RATE_LIMITED",
                    "Instagram rate-limited this account during upload.",
                    retry_after_sec=900,
                    http_status=429,
                ) from exc
            raise SidecarError(
                "IG_UPLOAD_FAILED",
                redact_text(str(exc)) or "Instagram upload failed.",
                http_status=502,
            ) from exc

        refreshed_after = self._serialize_settings(client)
        if refreshed_after and refreshed_after != lease.ig_session_json:
            try:
                await self.vault.save_session(account_id, refreshed_after, lease.version)
            except Exception:
                logger.warning("Failed to persist refreshed session after upload for %s", account_id)

        return UploadResult(
            media_id=_make_media_id(media),
            permalink=_make_permalink(media),
        ), None
