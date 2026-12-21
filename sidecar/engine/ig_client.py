"""Session-cached instagrapi upload and authentication engine backed by VaultClient."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any, NoReturn

import pyotp

from sidecar.engine.ig_models import (
    ChallengeInfo,
    LoginResult,
    UploadResult,
    VaultLease,
    build_challenge_info,
    challenge_from_exception,
    is_challenge_required,
    is_login_required,
    is_rate_limited,
    is_two_factor_required,
    make_media_id,
    make_permalink,
)
from sidecar.engine.ig_vault import VaultClient
from sidecar.security import SECRET_REGISTRY, SidecarError, redact_text

logger = logging.getLogger("sidecar.instagram")


def _default_client_factory() -> Any:
    from instagrapi import Client

    client = Client()
    client.delay_range = [2, 5]
    return client


def _serialize_settings(client: Any) -> str | None:
    try:
        settings = client.get_settings()
        if settings:
            return json.dumps(settings, separators=(",", ":"))
    except Exception:
        logger.debug("Could not serialize Instagram client settings")
    return None


def _load_settings_sync(client: Any, session_json: str | None) -> bool:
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


def _extract_handle(client: Any, fallback_username: str) -> str:
    try:
        info = client.account_info()
        username = getattr(info, "username", None)
        return f"@{username}" if username else f"@{fallback_username}"
    except Exception:
        return f"@{fallback_username}"


class InstagramEngine:
    def __init__(
        self,
        vault: VaultClient,
        *,
        client_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.vault = vault
        self._client_factory = client_factory or _default_client_factory
        self._pending_clients: dict[str, tuple[Any, VaultLease, ChallengeInfo]] = {}

    def get_pending_challenge(self, account_id: str) -> ChallengeInfo | None:
        entry = self._pending_clients.get(account_id)
        return entry[2] if entry is not None else None

    def clear_pending_challenge(self, account_id: str) -> None:
        self._pending_clients.pop(account_id, None)

    def _authenticate_sync(
        self,
        lease: VaultLease,
        *,
        force_full_login: bool = False,
        verification_code: str = "",
    ) -> tuple[Any, str | None, str | None]:
        client = self._client_factory()
        if hasattr(client, "delay_range"):
            client.delay_range = [2, 5]

        if _load_settings_sync(client, lease.ig_session_json) and not force_full_login:
            try:
                info = client.account_info()
                username = getattr(info, "username", None)
                handle = f"@{username}" if username else f"@{lease.username}"
                refreshed = _serialize_settings(client)
                changed = refreshed if refreshed and refreshed != lease.ig_session_json else None
                return client, handle, changed
            except Exception as exc:
                if not is_login_required(exc):
                    raise
                logger.info(
                    "Cached session expired for %s; performing full login.", lease.account_id
                )

        try:
            client.login(lease.username, lease.password, verification_code=verification_code)
        except Exception as exc:
            if is_two_factor_required(exc) and lease.totp_seed and not verification_code:
                totp_code = pyotp.TOTP(lease.totp_seed).now()
                SECRET_REGISTRY.register(totp_code)
                client.login(lease.username, lease.password, verification_code=totp_code)
            else:
                raise

        handle = _extract_handle(client, lease.username)
        refreshed = _serialize_settings(client)
        changed = refreshed if refreshed and refreshed != lease.ig_session_json else None
        return client, handle, changed

    def _store_pending(
        self, account_id: str, client: Any, lease: VaultLease, exc: BaseException
    ) -> ChallengeInfo:
        challenge = challenge_from_exception(account_id, exc)
        self._pending_clients[account_id] = (client, lease, challenge)
        return challenge

    def _raise_upload_error(
        self,
        account_id: str,
        client: Any,
        lease: VaultLease,
        exc: BaseException,
        *,
        default_message: str,
    ) -> NoReturn:
        if is_two_factor_required(exc) or is_challenge_required(exc):
            challenge = self._store_pending(account_id, client, lease, exc)
            raise SidecarError(
                "IG_CHALLENGE_REQUIRED",
                challenge.message,
                details={"challenge": challenge.to_event_payload()},
                http_status=409,
            ) from exc
        if is_rate_limited(exc):
            raise SidecarError(
                "RATE_LIMITED",
                "Instagram rate-limited this account. Cooling down.",
                retry_after_sec=900,
                http_status=429,
            ) from exc
        raise SidecarError(
            "IG_UPLOAD_FAILED",
            redact_text(str(exc)) or default_message,
            http_status=502,
        ) from exc

    def _handle_auth_exception(
        self, account_id: str, lease: VaultLease, exc: BaseException
    ) -> LoginResult:
        msg = redact_text(str(exc))
        if is_two_factor_required(exc) or is_challenge_required(exc):
            challenge = self._store_pending(account_id, self._client_factory(), lease, exc)
            return LoginResult(
                ok=False, status="challenge_required", challenge=challenge, error=msg
            )
        return LoginResult(ok=False, status="needs_auth", error=msg or "Authentication failed.")

    async def test_login(self, account_id: str) -> LoginResult:
        lease = await self.vault.lease_credentials(account_id)
        try:
            _client, handle, refreshed = await asyncio.to_thread(self._authenticate_sync, lease)
        except Exception as exc:
            return self._handle_auth_exception(account_id, lease, exc)
        self.clear_pending_challenge(account_id)
        if refreshed:
            await self.vault.save_session(account_id, refreshed, lease.version)
        return LoginResult(ok=True, status="ready", handle=handle)

    async def resolve_challenge(
        self, account_id: str, *, code: str | None = None, action: str | None = None
    ) -> LoginResult:
        if action == "cancel":
            self.clear_pending_challenge(account_id)
            return LoginResult(ok=False, status="needs_auth", error="Challenge cancelled by user.")
        pending = self._pending_clients.get(account_id)
        lease = (
            pending[1] if pending is not None else await self.vault.lease_credentials(account_id)
        )
        if action == "resend":
            info = (
                pending[2]
                if pending is not None
                else build_challenge_info(account_id, "sms", "Verification code resend requested.")
            )
            return LoginResult(ok=True, status="challenge_required", challenge=info)
        try:
            _client, handle, refreshed = await asyncio.to_thread(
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
        lease = await self.vault.lease_credentials(account_id)
        try:
            client, _handle, refreshed = await asyncio.to_thread(self._authenticate_sync, lease)
        except Exception as exc:
            self._raise_upload_error(
                account_id,
                self._client_factory(),
                lease,
                exc,
                default_message="Instagram login failed.",
            )

        if refreshed:
            lease.version = await self.vault.save_session(account_id, refreshed, lease.version)
            lease.ig_session_json = refreshed

        def _do_upload() -> Any:
            kwargs: dict[str, Any] = (
                {"thumbnail": cover_path} if cover_path is not None and cover_path.exists() else {}
            )
            return client.clip_upload(video_path, caption, **kwargs)

        try:
            media = await asyncio.to_thread(_do_upload)
        except Exception as exc:
            if is_login_required(exc):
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
                        media_id=make_media_id(media), permalink=make_permalink(media)
                    ), None
            self._raise_upload_error(
                account_id, client, lease, exc, default_message="Instagram upload failed."
            )

        refreshed_after = _serialize_settings(client)
        if refreshed_after and refreshed_after != lease.ig_session_json:
            try:
                await self.vault.save_session(account_id, refreshed_after, lease.version)
            except Exception:
                logger.warning(
                    "Failed to persist refreshed session after upload for %s", account_id
                )

        return UploadResult(media_id=make_media_id(media), permalink=make_permalink(media)), None
