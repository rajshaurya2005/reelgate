"""Backward-compatible Instagram engine facade re-exporting focused engine modules."""

from __future__ import annotations

from sidecar.engine.ig_client import InstagramEngine
from sidecar.engine.ig_models import (
    ChallengeInfo,
    LoginResult,
    UploadResult,
    VaultLease,
)
from sidecar.engine.ig_vault import VaultClient

__all__ = [
    "ChallengeInfo",
    "InstagramEngine",
    "LoginResult",
    "UploadResult",
    "VaultClient",
    "VaultLease",
]
