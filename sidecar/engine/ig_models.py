"""Instagram engine data models and exception classification helpers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sidecar.security import SECRET_REGISTRY, new_id, redact_text, utc_now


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


@dataclass
class ChallengeInfo:
    challenge_id: str
    account_id: str
    challenge_type: str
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
    status: str
    handle: str | None = None
    challenge: ChallengeInfo | None = None
    error: str | None = None


def exception_names(exc: BaseException) -> set[str]:
    return {cls.__name__ for cls in type(exc).__mro__}


def is_login_required(exc: BaseException) -> bool:
    return bool(exception_names(exc) & {"LoginRequired", "ClientLoginRequired"})


def is_two_factor_required(exc: BaseException) -> bool:
    return "TwoFactorRequired" in exception_names(exc)


def is_challenge_required(exc: BaseException) -> bool:
    return bool(
        exception_names(exc) & {"ChallengeRequired", "CaptchaChallengeRequired", "ChallengeError"}
    )


def is_rate_limited(exc: BaseException) -> bool:
    return bool(
        exception_names(exc) & {"RateLimitError", "ClientThrottledError", "FeedbackRequired"}
    )


def build_challenge_info(account_id: str, challenge_type: str, message: str) -> ChallengeInfo:
    expires = (
        (utc_now() + timedelta(minutes=10)).isoformat(timespec="seconds").replace("+00:00", "Z")
    )
    return ChallengeInfo(
        challenge_id=new_id("chg"),
        account_id=account_id,
        challenge_type=challenge_type,
        message=redact_text(message),
        expires_at=expires,
    )


def make_permalink(media: Any) -> str | None:
    code = getattr(media, "code", None)
    if code:
        return f"https://www.instagram.com/reel/{code}/"
    if isinstance(media, dict) and media.get("code"):
        return f"https://www.instagram.com/reel/{media['code']}/"
    return None


def make_media_id(media: Any) -> str:
    for attr in ("pk", "id"):
        val = getattr(media, attr, None)
        if val:
            return str(val)
    if isinstance(media, dict):
        for key in ("pk", "id"):
            if media.get(key):
                return str(media[key])
    return ""


def challenge_from_exception(account_id: str, exc: BaseException) -> ChallengeInfo:
    msg = redact_text(str(exc))
    if is_two_factor_required(exc):
        return build_challenge_info(
            account_id,
            "totp",
            "Instagram requested a two-factor verification code.",
        )
    ctype = "checkpoint_url" if "checkpoint" in msg.lower() else "unknown"
    text = (
        f"Instagram requested account verification: {msg}"
        if msg
        else "Instagram requested verification."
    )
    return build_challenge_info(account_id, ctype, text)
