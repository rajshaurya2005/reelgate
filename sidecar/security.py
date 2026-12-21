"""Security primitives: auth comparison, header checks, sanitization, redaction, and IDs."""

from __future__ import annotations

import hmac
import logging
import os
import re
import threading
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

ALLOWED_PROTOCOL_VERSIONS: frozenset[str] = frozenset({"2025-03-26", "2025-06-18"})
MAX_CAPTION_LEN = 2200
DEFAULT_MAX_HASHTAGS = 30

_CROCKFORD_BASE32 = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_HASHTAG_RE = re.compile(r"(?<![\w&])#\w+")

# Secret patterns scrubbed from logs and error messages.
_HEADER_SECRET_RE = re.compile(
    r"(?i)\b(authorization|x-internal-secret|cookie|set-cookie)\s*[:=]\s*([^\r\n,;\"']+)"
)
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_SENSITIVE_KV_RE = re.compile(
    r"""(?i)(["']?(?:password|totp_seed|ig_session_json|sessionid|authorization_data|mcp_token|internal_secret|csrftoken|ds_user_id|rur|cookies?|secret|api_key)["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;}&]+)"""
)


class SidecarError(Exception):
    """Structured recoverable error mapped to contract error codes."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        retry_after_sec: int | None = None,
        http_status: int = 400,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
        self.retry_after_sec = retry_after_sec
        self.http_status = http_status

    def to_mcp_error(self) -> dict[str, Any]:
        err: dict[str, Any] = {
            "code": self.code,
            "message": redact_text(self.message),
        }
        if self.retry_after_sec is not None:
            err["retry_after_sec"] = int(self.retry_after_sec)
        return {"error": err}

    def to_internal_error(self) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": redact_text(self.message),
                "details": redact_obj(self.details),
            }
        }


class SecretRegistry:
    """In-memory registry of exact secret values that must never appear in logs or errors."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._secrets: set[str] = set()

    def register(self, value: str | None) -> None:
        if not value or len(value) < 6:
            return
        with self._lock:
            self._secrets.add(value)

    def unregister(self, value: str | None) -> None:
        if not value:
            return
        with self._lock:
            self._secrets.discard(value)

    def scrub(self, text: str) -> str:
        with self._lock:
            secrets = sorted(self._secrets, key=len, reverse=True)
        for secret in secrets:
            if secret in text:
                text = text.replace(secret, "[REDACTED]")
        return text


SECRET_REGISTRY = SecretRegistry()


def redact_text(text: str) -> str:
    """Strip credentials, tokens, cookies, and session blobs from text."""
    if not text:
        return text
    result = SECRET_REGISTRY.scrub(text)
    result = _BEARER_RE.sub("Bearer [REDACTED]", result)
    result = _HEADER_SECRET_RE.sub(lambda m: f"{m.group(1)}: [REDACTED]", result)
    result = _SENSITIVE_KV_RE.sub(lambda m: f"{m.group(1)}[REDACTED]", result)
    return result


def redact_obj(value: Any) -> Any:
    """Recursively redact sensitive keys and string values in structured objects."""
    sensitive_keys = {
        "password",
        "totp_seed",
        "ig_session_json",
        "sessionid",
        "authorization_data",
        "authorization",
        "x-internal-secret",
        "internal_secret",
        "mcp_token",
        "cookies",
        "cookie",
        "set-cookie",
        "csrftoken",
        "ds_user_id",
        "rur",
    }
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            ks = str(k)
            if ks.lower() in sensitive_keys:
                out[ks] = "[REDACTED]"
            else:
                out[ks] = redact_obj(v)
        return out
    if isinstance(value, list):
        return [redact_obj(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_obj(item) for item in value)
    return value


class RedactingFilter(logging.Filter):
    """Logging filter that redacts secrets from formatted log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            record.msg = redact_text(rendered)
            record.args = ()
        except Exception:
            record.msg = "[LOG REDACTION ERROR]"
            record.args = ()
        return True


def utc_now() -> datetime:
    return datetime.now(UTC)


def utc_now_iso() -> str:
    return utc_now().isoformat(timespec="seconds").replace("+00:00", "Z")


def utc_today_date() -> str:
    return utc_now().date().isoformat()


def _encode_crockford(value: int, length: int) -> str:
    chars = ["0"] * length
    for i in range(length - 1, -1, -1):
        chars[i] = _CROCKFORD_BASE32[value & 0x1F]
        value >>= 5
    return "".join(chars)


def generate_ulid() -> str:
    """Generate a 26-character monotonic-ish ULID string."""
    ts_ms = int(utc_now().timestamp() * 1000)
    rand_bits = int.from_bytes(os.urandom(10), "big")
    combined = ((ts_ms & ((1 << 48) - 1)) << 80) | rand_bits
    return _encode_crockford(combined, 26)


def new_id(prefix: str) -> str:
    """Generate an opaque contract ID: acc_<ulid>, job_<ulid>, chg_<ulid>."""
    return f"{prefix}_{generate_ulid()}"


def constant_time_equals(a: str | None, b: str | None) -> bool:
    """Constant-time string comparison safe for non-ASCII inputs."""
    if not a or not b:
        return False
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def is_valid_host(host_header: str | None, mcp_port: int) -> bool:
    """Allow only strict loopback Host header values matching the configured MCP port."""
    if not host_header:
        return False
    normalized = host_header.strip().lower()
    return normalized in {f"127.0.0.1:{mcp_port}", f"localhost:{mcp_port}"}


def has_origin_header(headers: Mapping[str, str]) -> bool:
    """Return True if any Origin header is present (browser/DNS-rebinding defense)."""
    for key in headers:
        if key.lower() == "origin":
            return True
    return False


def extract_bearer_token(auth_header: str | None) -> str | None:
    """Extract Bearer token from Authorization header, or None if malformed."""
    if not auth_header:
        return None
    parts = auth_header.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token if token else None


def is_valid_protocol_version(version_header: str | None) -> bool:
    """Missing header is allowed (backward compat); present header must be supported."""
    if version_header is None or version_header.strip() == "":
        return True
    return version_header.strip() in ALLOWED_PROTOCOL_VERSIONS


def sanitize_caption(caption: str, max_hashtags: int = DEFAULT_MAX_HASHTAGS) -> str:
    """Sanitize Instagram caption per contract rules and enforce length/hashtag limits."""
    if not isinstance(caption, str):
        raise SidecarError("CAPTION_INVALID", "Caption must be a string.")
    normalized = caption.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _CONTROL_CHARS_RE.sub("", normalized).strip()
    if len(cleaned) < 1:
        raise SidecarError("CAPTION_INVALID", "Caption must not be empty.")
    if len(cleaned) > MAX_CAPTION_LEN:
        raise SidecarError(
            "CAPTION_INVALID",
            f"Caption exceeds maximum length of {MAX_CAPTION_LEN} characters.",
        )
    hashtags = _HASHTAG_RE.findall(cleaned)
    if len(hashtags) > max_hashtags:
        raise SidecarError(
            "CAPTION_INVALID",
            f"Caption has {len(hashtags)} hashtags, exceeding the limit of {max_hashtags}.",
        )
    return cleaned
