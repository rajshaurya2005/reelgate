"""Shared MCP server instructions, status enums, and output schemas."""

from __future__ import annotations

from typing import Any

SERVER_INSTRUCTIONS = (
    "reelgate manages Instagram Reels publishing from YouTube video URLs through a local "
    "approval-gated desktop app. Typical workflow: call list_accounts to discover valid "
    "account_id values and their status/daily_remaining, call inspect_video to verify "
    "compatibility and duplicate status before submission, call submit_reel with a unique "
    "idempotency_key (8-128 chars) to enqueue a job asynchronously, and poll get_job_status "
    "or list_jobs to track progress. Use cancel_job to stop a job that has not started "
    "uploading. Local filesystem paths and account credentials are never exposed."
)

JOB_STATUS_ENUM = [
    "queued",
    "downloading",
    "transcoding",
    "awaiting_approval",
    "scheduled",
    "uploading",
    "succeeded",
    "failed",
    "rejected",
    "cancelled",
]

JOB_STATUS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "job_id",
        "account_id",
        "canonical_url",
        "status",
        "progress_pct",
        "ig_media_id",
        "ig_permalink",
        "error_code",
        "error_message",
        "created_at",
        "updated_at",
    ],
    "properties": {
        "job_id": {"type": "string"},
        "account_id": {"type": "string"},
        "canonical_url": {"type": "string"},
        "status": {"type": "string", "enum": JOB_STATUS_ENUM},
        "progress_pct": {"type": "integer", "minimum": 0, "maximum": 100},
        "scheduled_for": {"type": ["string", "null"], "format": "date-time"},
        "ig_media_id": {"type": ["string", "null"]},
        "ig_permalink": {"type": ["string", "null"]},
        "error_code": {"type": ["string", "null"]},
        "error_message": {"type": ["string", "null"]},
        "created_at": {"type": "string", "format": "date-time"},
        "updated_at": {"type": "string", "format": "date-time"},
    },
    "additionalProperties": False,
}
