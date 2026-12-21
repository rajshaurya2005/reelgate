"""Backward-compatible JobStore facade composing focused SQLite repositories."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sidecar.db.accounts import AccountsRepository
from sidecar.db.connection import DatabaseConnection
from sidecar.db.jobs_mutations import JobsMutationRepository
from sidecar.db.jobs_queries import JobsQueryRepository
from sidecar.db.jobs_reconcile import reconcile_interrupted_jobs
from sidecar.db.models import (
    ACTIVE_JOB_STATUSES,
    DEDUP_IGNORED_STATUSES,
    NON_CANCELLABLE_STATUSES,
    SCHEMA_PATH,
    TERMINAL_JOB_STATUSES,
    VALID_ACCOUNT_STATUSES,
    VALID_JOB_STATUSES,
    VALID_POSTING_MODES,
    VALID_REFRAME_MODES,
    compute_request_hash,
    to_internal_job,
    to_mcp_account,
    to_mcp_job_status,
)
from sidecar.db.rate_limits import RateLimitsRepository


class JobStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._db = DatabaseConnection(db_path)
        self._accounts = AccountsRepository(self._db)
        self._rate_limits = RateLimitsRepository(self._db)
        self._job_queries = JobsQueryRepository(self._db)
        self._job_mutations = JobsMutationRepository(self._db, self._job_queries)

    @property
    def _lock(self) -> Any:
        return self._db.lock

    @property
    def _conn(self) -> Any:
        return self._db.conn

    def close(self) -> None:
        self._db.close()

    def append_audit(
        self,
        *,
        actor: str,
        event_type: str,
        account_id: str | None = None,
        job_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self._db.append_audit(
            actor=actor,
            event_type=event_type,
            account_id=account_id,
            job_id=job_id,
            details=details,
        )

    def create_account(self, **kwargs: Any) -> dict[str, Any]:
        return self._accounts.create_account(**kwargs)

    def get_account(self, account_id: str) -> dict[str, Any] | None:
        return self._accounts.get_account(account_id)

    def list_accounts(self) -> list[dict[str, Any]]:
        return self._accounts.list_accounts()

    def update_account(self, account_id: str, **fields: Any) -> dict[str, Any] | None:
        return self._accounts.update_account(account_id, **fields)

    def delete_account(self, account_id: str) -> tuple[bool, list[str]]:
        return self._accounts.delete_account(account_id)

    def check_rate_limit(self, account_id: str) -> tuple[bool, int | None]:
        return self._rate_limits.check_rate_limit(account_id)

    def record_upload_success(self, account_id: str, cooldown_minutes: int) -> None:
        self._rate_limits.record_upload_success(account_id, cooldown_minutes)

    def record_upload_failure(self, account_id: str, **kwargs: Any) -> None:
        self._rate_limits.record_upload_failure(account_id, **kwargs)

    def reconcile_interrupted_jobs(self) -> list[dict[str, Any]]:
        return reconcile_interrupted_jobs(self._db)

    def create_or_dedup_job(self, **kwargs: Any) -> tuple[dict[str, Any], bool]:
        return self._job_mutations.create_or_dedup_job(**kwargs)

    def update_job(self, job_id: str, **fields: Any) -> dict[str, Any] | None:
        return self._job_mutations.update_job(job_id, **fields)

    def transition_job(self, job_id: str, **kwargs: Any) -> dict[str, Any]:
        return self._job_mutations.transition_job(job_id, **kwargs)

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        return self._job_queries.get_job(job_id)

    def list_jobs(self, **kwargs: Any) -> tuple[list[dict[str, Any]], int]:
        return self._job_queries.list_jobs(**kwargs)

    def list_posted_accounts_for_video(self, video_id: str) -> list[str]:
        return self._job_queries.list_posted_accounts_for_video(video_id)

    def list_active_job_ids(self) -> set[str]:
        return self._job_queries.list_active_job_ids()

    def list_in_flight_jobs(self) -> list[dict[str, Any]]:
        return self._job_queries.list_in_flight_jobs()

    def list_due_scheduled_jobs(self, now_iso: str) -> list[dict[str, Any]]:
        return self._job_queries.list_due_scheduled_jobs(now_iso)

    def count_active_jobs(self) -> int:
        return self._job_queries.count_active_jobs()


__all__ = [
    "ACTIVE_JOB_STATUSES",
    "DEDUP_IGNORED_STATUSES",
    "NON_CANCELLABLE_STATUSES",
    "SCHEMA_PATH",
    "TERMINAL_JOB_STATUSES",
    "VALID_ACCOUNT_STATUSES",
    "VALID_JOB_STATUSES",
    "VALID_POSTING_MODES",
    "VALID_REFRAME_MODES",
    "JobStore",
    "compute_request_hash",
    "to_internal_job",
    "to_mcp_account",
    "to_mcp_job_status",
]
