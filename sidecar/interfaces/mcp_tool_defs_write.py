"""Mutating MCP tool schema definitions."""

from __future__ import annotations

import mcp.types as types

WRITE_TOOLS: list[types.Tool] = [
    types.Tool(
        name="submit_reel",
        title="Submit Reel Job",
        description=(
            "Enqueue an Instagram Reel publishing job for a YouTube video asynchronously and "
            "return immediately with job_id and initial status. Does not wait for download, "
            "transcoding, approval, or upload; use get_job_status to poll progress."
        ),
        input_schema={
            "type": "object",
            "required": ["account_id", "youtube_url", "caption", "idempotency_key"],
            "properties": {
                "account_id": {
                    "type": "string",
                    "description": "Opaque account ID from list_accounts.",
                },
                "youtube_url": {
                    "type": "string",
                    "description": "HTTPS YouTube video URL (watch, shorts, or youtu.be).",
                },
                "caption": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 2200,
                    "description": "Instagram Reel caption (1..2200 chars).",
                },
                "idempotency_key": {
                    "type": "string",
                    "minLength": 8,
                    "maxLength": 128,
                    "description": "Caller-generated unique key for safe retries.",
                },
                "cover_timestamp_sec": {
                    "type": "number",
                    "minimum": 0,
                    "description": (
                        "Optional cover frame offset in seconds relative to the resulting Reel "
                        "(0 = start of clip)."
                    ),
                },
                "clip_start_sec": {
                    "type": "number",
                    "minimum": 0,
                    "description": "Optional clip start offset in seconds.",
                },
                "clip_end_sec": {
                    "type": "number",
                    "exclusiveMinimum": 0,
                    "description": "Optional clip end offset in seconds.",
                },
                "reframe_mode": {
                    "type": "string",
                    "enum": ["original", "center_crop", "blur_pad"],
                    "default": "original",
                    "description": "Aspect-ratio framing mode for the output Reel.",
                },
                "scheduled_for": {
                    "type": ["string", "null"],
                    "format": "date-time",
                    "description": (
                        "Optional future RFC3339/ISO-8601 UTC timestamp (within 30 days) "
                        "to schedule upload instead of publishing immediately."
                    ),
                },
                "force_repost": {
                    "type": "boolean",
                    "default": False,
                    "description": "If true, bypass duplicate check and force the approval gate.",
                },
            },
            "additionalProperties": False,
        },
        output_schema={
            "type": "object",
            "required": [
                "job_id",
                "status",
                "approval_required",
                "canonical_url",
                "deduplicated",
            ],
            "properties": {
                "job_id": {"type": "string"},
                "status": {"type": "string", "enum": ["queued", "awaiting_approval", "duplicate"]},
                "approval_required": {"type": "boolean"},
                "canonical_url": {"type": "string"},
                "deduplicated": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
        annotations=types.ToolAnnotations(
            title="Submit Reel Job",
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    ),
    types.Tool(
        name="cancel_job",
        title="Cancel Reel Job",
        description=(
            "Cancel a job that has not yet entered uploading or a terminal state and remove "
            "its temporary media directory. Jobs already uploading or completed cannot be "
            "cancelled."
        ),
        input_schema={
            "type": "object",
            "required": ["job_id"],
            "properties": {"job_id": {"type": "string", "description": "Job ID to cancel."}},
            "additionalProperties": False,
        },
        output_schema={
            "type": "object",
            "required": ["job_id", "status", "cancelled"],
            "properties": {
                "job_id": {"type": "string"},
                "status": {"type": "string", "const": "cancelled"},
                "cancelled": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
        annotations=types.ToolAnnotations(
            title="Cancel Reel Job",
            read_only_hint=False,
            destructive_hint=True,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    ),
]
