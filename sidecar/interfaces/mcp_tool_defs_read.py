"""Read-only MCP tool schema definitions."""

from __future__ import annotations

import mcp.types as types

from sidecar.interfaces.mcp_schemas import JOB_STATUS_ENUM, JOB_STATUS_SCHEMA

READ_TOOLS: list[types.Tool] = [
    types.Tool(
        name="list_accounts",
        title="List Instagram Accounts",
        description=(
            "List configured Instagram accounts with opaque account_id, handle, status, "
            "posting mode, cooldown, and remaining daily quota. Does not return credentials "
            "or session data."
        ),
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        output_schema={
            "type": "object",
            "required": ["accounts"],
            "properties": {
                "accounts": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": [
                            "account_id",
                            "label",
                            "handle",
                            "status",
                            "posting_mode",
                            "style_hint",
                            "cooldown_until",
                            "daily_remaining",
                        ],
                        "properties": {
                            "account_id": {"type": "string"},
                            "label": {"type": "string"},
                            "handle": {"type": "string"},
                            "status": {
                                "type": "string",
                                "enum": [
                                    "ready",
                                    "needs_auth",
                                    "challenge_required",
                                    "rate_limited",
                                    "disabled",
                                ],
                            },
                            "posting_mode": {
                                "type": "string",
                                "enum": ["approval_required", "auto_post"],
                            },
                            "style_hint": {"type": ["string", "null"]},
                            "cooldown_until": {"type": ["string", "null"], "format": "date-time"},
                            "daily_remaining": {"type": "integer", "minimum": 0},
                        },
                        "additionalProperties": False,
                    },
                }
            },
            "additionalProperties": False,
        },
        annotations=types.ToolAnnotations(
            title="List Instagram Accounts",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    ),
    types.Tool(
        name="inspect_video",
        title="Inspect YouTube Video",
        description=(
            "Fetch metadata for a YouTube video URL without downloading media or creating a job. "
            "Returns canonical URL, duration, dimensions, aspect ratio, Reel compatibility, "
            "warnings, and accounts where the video was already posted or is in-flight."
        ),
        input_schema={
            "type": "object",
            "required": ["youtube_url"],
            "properties": {
                "youtube_url": {
                    "type": "string",
                    "description": "HTTPS YouTube video URL (watch, shorts, or youtu.be).",
                }
            },
            "additionalProperties": False,
        },
        output_schema={
            "type": "object",
            "required": [
                "video_id",
                "canonical_url",
                "title",
                "duration_sec",
                "width",
                "height",
                "aspect_ratio",
                "reel_compatible",
                "warnings",
                "already_posted_accounts",
            ],
            "properties": {
                "video_id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{11}$"},
                "canonical_url": {"type": "string"},
                "title": {"type": "string"},
                "duration_sec": {"type": "number", "minimum": 0},
                "width": {"type": "integer", "minimum": 0},
                "height": {"type": "integer", "minimum": 0},
                "aspect_ratio": {"type": "string"},
                "reel_compatible": {"type": "boolean"},
                "warnings": {"type": "array", "items": {"type": "string"}},
                "already_posted_accounts": {"type": "array", "items": {"type": "string"}},
            },
            "additionalProperties": False,
        },
        annotations=types.ToolAnnotations(
            title="Inspect YouTube Video",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    ),
    types.Tool(
        name="get_job_status",
        title="Get Job Status",
        description=(
            "Fetch the current status, progress, Instagram permalink, and sanitized error "
            "details for a single job by job_id. Does not return local filesystem paths."
        ),
        input_schema={
            "type": "object",
            "required": ["job_id"],
            "properties": {
                "job_id": {
                    "type": "string",
                    "description": "Job ID returned by submit_reel or list_jobs.",
                }
            },
            "additionalProperties": False,
        },
        output_schema=JOB_STATUS_SCHEMA,
        annotations=types.ToolAnnotations(
            title="Get Job Status",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    ),
    types.Tool(
        name="list_jobs",
        title="List Reel Jobs",
        description=(
            "List recent Reel jobs filtered by optional account_id and status, newest first. "
            "Does not return local filesystem paths or media binaries."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "account_id": {
                    "type": "string",
                    "description": "Filter by opaque account_id.",
                },
                "status": {
                    "type": "string",
                    "enum": JOB_STATUS_ENUM,
                    "description": "Filter by job status.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "default": 20,
                    "description": "Maximum number of jobs returned (1..50).",
                },
            },
            "additionalProperties": False,
        },
        output_schema={
            "type": "object",
            "required": ["jobs"],
            "properties": {
                "jobs": {
                    "type": "array",
                    "items": JOB_STATUS_SCHEMA,
                }
            },
            "additionalProperties": False,
        },
        annotations=types.ToolAnnotations(
            title="List Reel Jobs",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    ),
]
