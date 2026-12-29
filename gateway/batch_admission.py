"""Pure admission decision for a Gateway Batch v1 Issue."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .batch_lifecycle import (
    BATCH_STATE_MARKER,
    BatchLifecycleError,
    create_batch_state,
    parse_batch_state,
    render_batch_state,
)
from .batch_request import GatewayBatch
from .target_visibility import check_batch_target_visibility


TRUSTED_STATE_AUTHORS = frozenset({
    "github-actions[bot]",
    "mojtaba-repository-automation[bot]",
})


class BatchAdmissionError(ValueError):
    """The batch Issue cannot be admitted without violating a fail-closed invariant."""


@dataclass(frozen=True)
class BatchAdmission:
    batch: GatewayBatch
    state: dict[str, Any]
    state_marker: str
    state_created: bool


def admit_batch_issue(
    issue: dict[str, Any],
    *,
    policy: dict[str, Any],
    public_installation_repositories: list[str] | tuple[str, ...],
    gateway_repository: str,
    app_token: str,
    gateway_sha: str,
    existing_comments: list[dict[str, Any]],
    admission_run_id: int = 0,
    admission_run_attempt: int = 0,
    admission_workflow_ref: str = "",
) -> BatchAdmission:
    """Validate an open Issue and either reuse its exact state or create its first marker.

    The caller owns duplicate batch-ID lookup and the single serialized writer. This
    function performs no GitHub I/O and never changes Issue labels or comments.
    """
    if not isinstance(issue, dict) or "pull_request" in issue or issue.get("state") != "open":
        raise BatchAdmissionError("only an open GitHub Issue can be admitted")
    issue_number = issue.get("number")
    actor = issue.get("user")
    actor_id = actor.get("id") if isinstance(actor, dict) else None
    if type(issue_number) is not int or issue_number <= 0 or type(actor_id) is not int or actor_id <= 0:
        raise BatchAdmissionError("Issue and authenticated actor identities are incomplete")
    body = issue.get("body")
    try:
        batch = check_batch_target_visibility(
            body,
            policy,
            actor_id,
            gateway_repository,
            app_token,
            public_installation_repositories,
        )
    except Exception as exc:
        raise BatchAdmissionError("batch envelope, actor, or public installation proof is invalid") from exc

    if not isinstance(existing_comments, list):
        raise BatchAdmissionError("existing Issue comment inventory is incomplete")
    matching: list[dict[str, Any]] = []
    for comment in existing_comments:
        if not isinstance(comment, dict):
            raise BatchAdmissionError("existing Issue comment inventory contains an invalid entry")
        author = comment.get("user")
        login = author.get("login") if isinstance(author, dict) else None
        comment_body = comment.get("body")
        if login in TRUSTED_STATE_AUTHORS and isinstance(comment_body, str) and comment_body.startswith(BATCH_STATE_MARKER):
            try:
                state = parse_batch_state(comment_body)
            except BatchLifecycleError as exc:
                raise BatchAdmissionError("trusted batch state marker is malformed") from exc
            if (
                state.get("issue_number") != issue_number
                or state.get("batch_id") != batch.batch_id
                or state.get("manifest_digest") != batch.manifest_digest
            ):
                raise BatchAdmissionError("existing batch state marker does not match the immutable Issue manifest")
            matching.append(state)
    if matching:
        # REST comment pagination is chronological; the last exact marker is the
        # durable state head. Earlier trusted markers remain immutable audit history.
        state = matching[-1]
        return BatchAdmission(
            batch=batch,
            state=state,
            state_marker=render_batch_state(state),
            state_created=False,
        )

    try:
        state = create_batch_state(
            batch,
            issue_number=issue_number,
            gateway_sha=gateway_sha,
            admitted_at=issue.get("created_at", ""),
            admission_run_id=admission_run_id,
            admission_run_attempt=admission_run_attempt,
            admission_workflow_ref=admission_workflow_ref,
        )
        marker = render_batch_state(state)
    except (BatchLifecycleError, TypeError, ValueError) as exc:
        raise BatchAdmissionError("initial batch state cannot be created") from exc
    return BatchAdmission(batch=batch, state=state, state_marker=marker, state_created=True)
