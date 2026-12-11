"""Issue lifecycle policy for Gateway execution results."""
from __future__ import annotations

from typing import Final

_CLOSE_REASONS: Final[dict[str, str]] = {
    "ok": "completed",
    "cancelled": "not_planned",
}


def close_reason_for_result(status: object) -> str | None:
    """Return a GitHub close reason only when the result carries closure intent.

    Technical failures, partial results, dispatched work, and unknown statuses
    remain open for diagnosis or follow-up. not_planned is reserved for an
    explicit cancellation result; privacy redaction is handled separately by
    the privacy-cleanup workflow.
    """
    if not isinstance(status, str):
        return None
    return _CLOSE_REASONS.get(status)
