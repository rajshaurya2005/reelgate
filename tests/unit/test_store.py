from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from sidecar.db.store import JobStore
from sidecar.security import SidecarError, utc_now
from tests.unit.helpers import setup_ig_orchestrator


async def test_10x_concurrent_idempotency_conflict_url_variants_and_force_repost(
    tmp_path: Path,
) -> None:
    orch, _state = setup_ig_orchestrator(tmp_path)
    orch.store.create_account(
        account_id="acc_01",
        label="Main",
        handle="@main",
        posting_mode="auto_post",
        cooldown_minutes=0,
        daily_cap=10,
        status="ready",
    )

    with patch.object(orch, "_schedule_media_job", return_value=None):
        results = await asyncio.gather(
            *[
                orch.submit_reel(
                    account_id="acc_01",
                    youtube_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                    caption="Hello #reels",
                    idempotency_key="idem-key-12345",
                )
                for _ in range(10)
            ]
        )
        job_ids = {r["job_id"] for r in results}
        assert len(job_ids) == 1
        assert sum(1 for r in results if not r["deduplicated"]) == 1
        assert sum(1 for r in results if r["deduplicated"]) == 9

        with pytest.raises(SidecarError) as exc:
            await orch.submit_reel(
                account_id="acc_01",
                youtube_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                caption="Different caption",
                idempotency_key="idem-key-12345",
            )
        assert exc.value.code == "IDEMPOTENCY_CONFLICT"

        for idx, variant in enumerate(
            [
                "https://youtu.be/dQw4w9WgXcQ",
                "https://www.youtube.com/shorts/dQw4w9WgXcQ",
                "https://www.youtube.com/watch?v=dQw4w9WgXcQ&si=tracking",
            ]
        ):
            with pytest.raises(SidecarError) as exc:
                await orch.submit_reel(
                    account_id="acc_01",
                    youtube_url=variant,
                    caption="Hello #reels",
                    idempotency_key=f"idem-var-{idx:05d}",
                )
            assert exc.value.code == "DUPLICATE_CONTENT"

        forced = await orch.submit_reel(
            account_id="acc_01",
            youtube_url="https://youtu.be/dQw4w9WgXcQ",
            caption="Repost #reels",
            idempotency_key="idem-force-0001",
            force_repost=True,
        )
        assert forced["deduplicated"] is False
        assert forced["approval_required"] is True
        assert forced["job_id"] not in job_ids

    orch.store.close()


def test_store_account_crud_rate_limits_and_reconciliation(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs.db")
    try:
        acc = store.create_account(
            account_id="acc_01",
            label="Main",
            handle="@main",
            posting_mode="approval_required",
            cooldown_minutes=15,
            daily_cap=2,
            status="ready",
        )
        assert acc["account_id"] == "acc_01"
        assert acc["daily_remaining"] == 2

        updated = store.update_account("acc_01", label="Renamed", status="ready")
        assert updated is not None and updated["label"] == "Renamed"

        allowed, retry_after = store.check_rate_limit("acc_01")
        assert allowed is True and retry_after is None

        store.record_upload_success("acc_01", 15)
        allowed, retry_after = store.check_rate_limit("acc_01")
        assert allowed is False and retry_after is not None and retry_after > 0

        job, dedup = store.create_or_dedup_job(
            account_id="acc_01",
            idempotency_key="idem-store-0001",
            video_id="ccccccccccc",
            canonical_url="https://www.youtube.com/watch?v=ccccccccccc",
            caption="Store test",
            cover_timestamp_sec=None,
            force_repost=False,
            approval_required=True,
        )
        assert dedup is False
        store.update_job(job["job_id"], status="transcoding")

        reconciled = store.reconcile_interrupted_jobs()
        assert len(reconciled) == 1
        assert reconciled[0]["status"] == "failed"
        assert reconciled[0]["error_code"] == "INTERRUPTED_BY_RESTART"

        existed, cancelled_ids = store.delete_account("acc_01")
        assert existed is True
        assert cancelled_ids == []
        assert store.get_account("acc_01") is None
        assert utc_now() < utc_now() + timedelta(seconds=1)
    finally:
        store.close()
