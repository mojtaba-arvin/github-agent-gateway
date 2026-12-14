"""Issue lifecycle policy for Gateway execution results."""
from __future__ import annotations

from typing import Final

_CLOSE_REASONS: Final[dict[str, str]] = {
    "ok": "completed",
    "cancelled": "not_planned",
    "rejected": "not_planned",
    "duplicate": "not_planned",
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


_FAILURE_NOT_PLANNED_CATEGORIES: Final[frozenset[str]] = frozenset({
    "DUPLICATE_IDEMPOTENCY_KEY",
    "DUPLICATE_REQUEST_ID",
})

_FAILURE_CLOSE_CATEGORIES: Final[frozenset[str]] = frozenset({
    "EXECUTOR_REJECTED",
    "VALIDATION_FAILED",
    "NOT_FOUND",
    "FORBIDDEN",
    "UNAUTHENTICATED",
    "CONFLICT",
})


def close_reason_for_failure(category: object, retryable: object) -> str | None:
    """Close only a published, deterministic, non-retryable executor failure.

    Ambiguous post-write outcomes, transport failures, rate limits, and
    unclassified/pre-execution failures remain open for reconciliation.
    """
    if retryable is not False and retryable != "false":
        return None
    if not isinstance(category, str):
        return None
    if category in _FAILURE_NOT_PLANNED_CATEGORIES:
        return "not_planned"
    if category in _FAILURE_CLOSE_CATEGORIES:
        return "completed"
    return None
