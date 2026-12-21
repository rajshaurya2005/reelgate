"""SQLite WAL connection wrapper with explicit BEGIN IMMEDIATE transactions and audit writes."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any

from sidecar.db.migrations import run_migrations
from sidecar.db.models import SCHEMA_PATH
from sidecar.security import utc_now_iso


class DatabaseConnection:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.lock = threading.RLock()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(db_path.parent, 0o700)
        except OSError:
            pass
        self.conn = sqlite3.connect(
            str(db_path),
            check_same_thread=False,
            isolation_level=None,
            timeout=5.0,
        )
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL;")
            self.conn.execute("PRAGMA busy_timeout=5000;")
            self.conn.execute("PRAGMA synchronous=NORMAL;")
            self.conn.execute("PRAGMA foreign_keys=ON;")
            run_migrations(self.conn)
            self.conn.executescript(schema_sql)

    def close(self) -> None:
        with self.lock:
            self.conn.close()

    def begin_immediate(self) -> None:
        self.conn.execute("BEGIN IMMEDIATE")

    def insert_audit(
        self,
        *,
        actor: str,
        event_type: str,
        account_id: str | None = None,
        job_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO audit_log (ts, actor, event_type, account_id, job_id, details_json)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                utc_now_iso(),
                actor,
                event_type,
                account_id,
                job_id,
                json.dumps(details or {}, separators=(",", ":")),
            ),
        )

    def append_audit(
        self,
        *,
        actor: str,
        event_type: str,
        account_id: str | None = None,
        job_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        with self.lock:
            self.begin_immediate()
            try:
                self.insert_audit(
                    actor=actor,
                    event_type=event_type,
                    account_id=account_id,
                    job_id=job_id,
                    details=details,
                )
                self.conn.execute("COMMIT")
            except Exception:
                self.conn.execute("ROLLBACK")
                raise
