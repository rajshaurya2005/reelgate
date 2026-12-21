"""Account login verification and interactive challenge resolution workflows."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sidecar.core.events import EventBus
from sidecar.db.store import JobStore
from sidecar.engine.instagram import ChallengeInfo, InstagramEngine, LoginResult
from sidecar.security import SidecarError, utc_now_iso


def _apply_login_outcome(
    account_id: str,
    account: dict[str, Any],
    res: LoginResult,
    *,
    store: JobStore,
    events: EventBus,
    pending_challenges: dict[str, ChallengeInfo],
) -> None:
    if res.ok and res.status == "ready":
        store.update_account(
            account_id,
            status="ready",
            handle=res.handle or account["handle"],
            last_login_at=utc_now_iso(),
            last_error=None,
        )
        pending_challenges.pop(account_id, None)
    elif res.status == "challenge_required" and res.challenge is not None:
        pending_challenges[account_id] = res.challenge
        store.update_account(account_id, status="challenge_required", last_error=res.error)
        events.publish("account:challenge_required", res.challenge.to_event_payload())
    else:
        store.update_account(account_id, status="needs_auth", last_error=res.error)


async def test_account_login(
    account_id: str,
    *,
    store: JobStore,
    ig_engine: InstagramEngine,
    events: EventBus,
    pending_challenges: dict[str, ChallengeInfo],
) -> LoginResult:
    account = store.get_account(account_id)
    if account is None:
        raise SidecarError("ACCOUNT_NOT_FOUND", f"Account {account_id} not found.", http_status=404)
    res = await ig_engine.test_login(account_id)
    _apply_login_outcome(
        account_id,
        account,
        res,
        store=store,
        events=events,
        pending_challenges=pending_challenges,
    )
    return res


async def resolve_account_challenge(
    account_id: str,
    *,
    code: str | None = None,
    action: str | None = None,
    store: JobStore,
    ig_engine: InstagramEngine,
    events: EventBus,
    pending_challenges: dict[str, ChallengeInfo],
    jobs_waiting_challenge: dict[str, set[str]],
    schedule_upload_fn: Callable[[str], None],
) -> LoginResult:
    account = store.get_account(account_id)
    if account is None:
        raise SidecarError("ACCOUNT_NOT_FOUND", f"Account {account_id} not found.", http_status=404)
    res = await ig_engine.resolve_challenge(account_id, code=code, action=action)
    _apply_login_outcome(
        account_id,
        account,
        res,
        store=store,
        events=events,
        pending_challenges=pending_challenges,
    )
    if res.ok and res.status == "ready":
        waiting = jobs_waiting_challenge.pop(account_id, set())
        for job_id in sorted(waiting):
            job = store.get_job(job_id)
            if (
                job
                and job["status"] == "awaiting_approval"
                and job.get("error_code") == "IG_CHALLENGE_REQUIRED"
            ):
                resumed = store.update_job(
                    job_id,
                    status="queued",
                    error_code=None,
                    error_message=None,
                )
                if resumed:
                    events.publish("job:updated", {"job": resumed})
                schedule_upload_fn(job_id)
    return res
