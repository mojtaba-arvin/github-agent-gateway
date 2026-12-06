"""Queue selection and lease recovery primitives for the GitHub Issue-backed inbox."""
from __future__ import annotations
from datetime import datetime, timezone
from typing import Any, Iterable
from .core import Command, CommandError, select_next, stale_claimed, transition

class IssueQueue:
    """Adapter contract: callers supply normalized issue records fetched from the private inbox.

    GitHub Issues are durable records; a single Actions concurrency group serializes claims.
    GitHub does not expose compare-and-swap for Issue labels/comments, so this is deliberately
    at-least-once. Every mutation must be guarded by an idempotency marker and read-back.
    """
    def __init__(self, *, lease_minutes: int = 20):
        self.lease_minutes = lease_minutes

    def choose(self, records: Iterable[dict[str, Any]], now: datetime | None = None) -> dict[str, Any] | None:
        instant = now or datetime.now(timezone.utc)
        candidates: list[tuple[Command, dict[str, Any]]] = []
        for record in records:
            if record.get("state") != "open" or record.get("gateway_state", "queued") != "queued":
                continue
            try:
                command = Command.parse(record["command"])
            except (KeyError, CommandError):
                continue
            candidates.append((command, record))
        if not candidates:
            return None
        selected = select_next((item[0] for item in candidates), instant)
        return next(record for command, record in candidates if command.request_id == selected.request_id)

    def recoverable(self, state: str, claimed_at: datetime, now: datetime | None = None) -> bool:
        return stale_claimed(state, claimed_at, now or datetime.now(timezone.utc), self.lease_minutes)

    @staticmethod
    def move(state: str, target: str) -> str:
        return transition(state, target)
