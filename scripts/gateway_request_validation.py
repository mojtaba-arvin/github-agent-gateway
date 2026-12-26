"""Fail-closed validation for Gateway consumer source-issue lifecycle."""

from __future__ import annotations

import json
from typing import Any

TRUSTED_RESULT_AUTHOR_ID = 41898282
TRUSTED_RESULT_AUTHOR_LOGIN = "github-actions[bot]"


class GatewayRequestValidationError(ValueError):
    """Raised when a Gateway consumer source issue cannot be trusted."""


def _gateway_result_payload(comment: dict[str, Any]) -> dict[str, Any] | None:
    user = comment.get("user") or {}
    if (
        user.get("id") != TRUSTED_RESULT_AUTHOR_ID
        or user.get("login") != TRUSTED_RESULT_AUTHOR_LOGIN
    ):
        return None

    body = comment.get("body") or ""
    if not body.startswith("gateway-result:v1"):
        return None
    marker = "JSON result:"
    if marker not in body:
        return None

    try:
        payload = json.loads(body.rsplit(marker, 1)[1].strip())
    except (json.JSONDecodeError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


def _is_verified_dispatch_result(
    result: dict[str, Any],
    *,
    expected_request_id: str,
    expected_repository: str,
    expected_workflow: str,
    expected_ref: str,
) -> bool:
    if (
        result.get("status") != "dispatched"
        or result.get("operation") != "workflow.dispatch"
        or result.get("request_id") != expected_request_id
        or result.get("repository") != expected_repository
    ):
        return False

    data = result.get("data")
    if not isinstance(data, dict):
        return False
    if (
        data.get("request_id") != expected_request_id
        or data.get("repository") != expected_repository
        or data.get("workflow_path") != expected_workflow
        or data.get("target_ref") != expected_ref
        or data.get("status") not in {"queued", "in_progress", "completed"}
    ):
        return False
    if data.get("status") == "completed" and data.get("conclusion") != "success":
        return False

    target_workflow = data.get("target_workflow")
    if target_workflow is not None:
        if not isinstance(target_workflow, dict):
            return False
        if target_workflow.get("status") not in {"queued", "in_progress", "completed"}:
            return False
        if (
            target_workflow.get("status") == "completed"
            and target_workflow.get("conclusion") != "success"
        ):
            return False

    run_id = data.get("run_id")
    if isinstance(run_id, bool) or not isinstance(run_id, int) or run_id <= 0:
        return False

    mutations = result.get("mutation_evidence")
    if not isinstance(mutations, list):
        return False
    for mutation in mutations:
        if not isinstance(mutation, dict):
            continue
        path = mutation.get("path") or ""
        if (
            mutation.get("accepted") is not True
            or mutation.get("method") != "POST"
            or mutation.get("http_status") not in {200, 201, 202, 204}
            or "/actions/workflows/" not in path
            or "/dispatches" not in path
        ):
            continue
        readbacks = mutation.get("readbacks")
        if not isinstance(readbacks, list):
            continue
        if any(
            isinstance(readback, dict)
            and readback.get("method") == "GET"
            and readback.get("http_status") == 200
            and f"/actions/runs/{run_id}" in (readback.get("path") or "")
            for readback in readbacks
        ):
            return True
    return False


def validate_source_issue_state(
    issue: dict[str, Any],
    comments: list[dict[str, Any]],
    *,
    expected_request_id: str,
    expected_repository: str,
    expected_workflow: str,
    expected_ref: str = "main",
) -> str:
    """Accept an open request, or a queue-closed request with exact dispatch proof.

    The Gateway Inbox closes a source Issue after it successfully dispatches the
    consumer workflow. A closed Issue is therefore valid only when a trusted
    GitHub Actions result comment proves the matching dispatch and exact run
    read-back. Failed or ambiguous dispatches remain rejected.
    """
    if not isinstance(issue, dict):
        raise GatewayRequestValidationError("source issue payload is invalid")
    if "pull_request" in issue:
        raise GatewayRequestValidationError("source must be a Gateway Issue, not a pull request")

    state = issue.get("state")
    if state == "open":
        return "open"
    if state != "closed" or issue.get("state_reason") != "completed":
        raise GatewayRequestValidationError(
            "closed source issue must be completed by the Gateway Inbox"
        )
    if not isinstance(comments, list):
        raise GatewayRequestValidationError("source issue comments are invalid")

    for comment in comments:
        if not isinstance(comment, dict):
            continue
        result = _gateway_result_payload(comment)
        if result is not None and _is_verified_dispatch_result(
            result,
            expected_request_id=expected_request_id,
            expected_repository=expected_repository,
            expected_workflow=expected_workflow,
            expected_ref=expected_ref,
        ):
            return "closed_after_verified_dispatch"

    raise GatewayRequestValidationError(
        "closed source issue lacks a matching successful Gateway dispatch result"
    )
