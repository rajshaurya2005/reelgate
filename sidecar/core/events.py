"""Async SSE fan-out event bus and redacted log forwarding handler."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from sidecar.security import redact_text, utc_now_iso


class EventBus:
    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[tuple[str, dict[str, Any]]]] = set()

    def subscribe(self) -> asyncio.Queue[tuple[str, dict[str, Any]]]:
        q: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue(maxsize=256)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[tuple[str, dict[str, Any]]]) -> None:
        self._subscribers.discard(q)

    def publish(self, event: str, payload: dict[str, Any]) -> None:
        dead: list[asyncio.Queue[tuple[str, dict[str, Any]]]] = []
        for q in self._subscribers:
            try:
                q.put_nowait((event, payload))
            except asyncio.QueueFull:
                dead.append(q)
        for q in dead:
            self._subscribers.discard(q)


class SSELogHandler(logging.Handler):
    def __init__(self, event_bus: EventBus) -> None:
        super().__init__()
        self._bus = event_bus

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._bus.publish(
                "log:line",
                {
                    "ts": utc_now_iso(),
                    "level": record.levelname,
                    "logger": record.name,
                    "message": redact_text(record.getMessage()),
                },
            )
        except Exception:
            pass
