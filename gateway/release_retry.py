"""Strict validation for one explicitly authorized release-workflow retry."""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from .api_contract import parse_request, request_digest, release_workflow_idempotency_key

RECONCILIATION_MARKER = "gateway-reconciliation:v1"
TRUSTED_RECONCILIATION_AUTHORS = frozenset({
    "github-actions[bot]",
    "mojtaba-repository-automation[bot]",
})
SAFE_RETRY_REASON = "RELEASE_WORKFLOW_SAFE_TO_RETRY"
SAFE_RETRY_RESOLUTION = "safe_to_retry"


class ReleaseRetryValidationError(ValueError):
    """The predecessor does not prove that one semantic release retry is safe."""


def _comment_author(comment: dict[str, Any]) -> str:
    author = comment.get("author")
    if isinstance(author, dict):
        return str(author.get("login") or "")
    user = comment.get("user")
    if isinstance(user, dict):
        return str(user.get("login") or "")
    return ""


def _comment_created_at(comment: dict[str, Any]) -> str:
    return str(comment.get("createdAt") or comment.get("created_at") or "")


def _comment_time(value: str) -> float:
    if not value:
        return 0.0
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.timestamp()
    except (ValueError, OverflowError):
        return 0.0


def _marker_payload(body: Any, marker: str) -> dict[str, Any] | None:
    if not isinstance(body, str) or not body.startswith(marker):
        return None
    try:
        value = json.loads(body[len(marker):].strip())
    except (json.JSONDecodeError, TypeError):
        return None
    return value if isinstance(value, dict) else None


def verify_release_retry_predecessor(
    issue: dict[str, Any],
    comments: list[dict[str, Any]],
    *,
    expected_issue_number: int,
    expected_repository: str,
    expected_idempotency_key: str,
) -> dict[str, Any]:
    """Verify the latest trusted closed receipt and return the one failed run it permits ignoring.

    This helper is deliberately read-only. It accepts both REST Issue/comment objects and
    GraphQL Issue/comment nodes so preview, claim admission, and execution share one rule.
    """
    if not isinstance(issue, dict) or type(expected_issue_number) is not int or expected_issue_number <= 0:
        raise ReleaseRetryValidationError("release retry predecessor identity is invalid")
    if type(issue.get("number")) is not int or issue.get("number") != expected_issue_number:
        raise ReleaseRetryValidationError("release retry predecessor Issue number does not match")
    if str(issue.get("state") or "").casefold() != "closed":
        raise ReleaseRetryValidationError("release retry predecessor Issue is not closed")
    body = issue.get("body")
    if not isinstance(body, str):
        raise ReleaseRetryValidationError("release retry predecessor has no request body")
    try:
        predecessor = parse_request(body)
    except Exception as exc:
        raise ReleaseRetryValidationError("release retry predecessor request is invalid") from exc
    if predecessor.operation != "rest.releases.publish_from_workflow":
        raise ReleaseRetryValidationError("release retry predecessor operation does not match")
    if predecessor.repository.casefold() != expected_repository.casefold():
        raise ReleaseRetryValidationError("release retry predecessor repository does not match")
    if predecessor.params.get("retry_of_issue_number") is not None:
        raise ReleaseRetryValidationError("chained release retries are not permitted")
    semantic_key = release_workflow_idempotency_key(predecessor.repository, predecessor.params)
    if not isinstance(expected_idempotency_key, str) or not expected_idempotency_key:
        raise ReleaseRetryValidationError("release retry idempotency key is missing")
    if semantic_key != expected_idempotency_key:
        raise ReleaseRetryValidationError("release retry semantic idempotency key does not match predecessor")
    digest = request_digest(body)

    if not isinstance(comments, list):
        raise ReleaseRetryValidationError("release retry predecessor comment inventory is incomplete")
    notices: list[tuple[float, int, dict[str, Any], dict[str, Any]]] = []
    for index, comment in enumerate(comments):
        if not isinstance(comment, dict) or _comment_author(comment) not in TRUSTED_RECONCILIATION_AUTHORS:
            continue
        payload = _marker_payload(comment.get("body"), RECONCILIATION_MARKER)
        if payload is None:
            continue
        if (
            payload.get("issue_number") != expected_issue_number
            or payload.get("request_id") != predecessor.request_id
            or payload.get("request_digest") != digest
            or str(payload.get("repository") or "").casefold() != expected_repository.casefold()
            or payload.get("operation") != predecessor.operation
        ):
            continue
        notices.append((_comment_time(_comment_created_at(comment)), index, payload, comment))
    if not notices:
        raise ReleaseRetryValidationError("no trusted reconciliation receipt exists for the predecessor")
    _created, _index, receipt, source_comment = max(notices, key=lambda item: (item[0], item[1]))

    if receipt.get("schema_version") != 1:
        raise ReleaseRetryValidationError("release retry reconciliation receipt schema is unsupported")
    if receipt.get("diagnosis_status") != "resolved":
        raise ReleaseRetryValidationError("release retry reconciliation receipt is not resolved")
    if receipt.get("reason_code") != SAFE_RETRY_REASON or receipt.get("resolution") != SAFE_RETRY_RESOLUTION:
        raise ReleaseRetryValidationError("latest predecessor reconciliation receipt does not authorize a safe release retry")
    if receipt.get("retry_authorized") is not True or receipt.get("close_reason") != "not_planned":
        raise ReleaseRetryValidationError("predecessor reconciliation receipt does not authorize retry")
    if receipt.get("evidence_complete") is not True or receipt.get("missing_evidence") != []:
        raise ReleaseRetryValidationError("predecessor reconciliation evidence is incomplete")

    evidence = receipt.get("evidence")
    if not isinstance(evidence, dict):
        raise ReleaseRetryValidationError("predecessor reconciliation evidence is missing")
    params = predecessor.params
    expected_fields = {
        "idempotency_key": semantic_key,
        "tag_name": params.get("tag_name"),
        "target_sha": params.get("target_sha"),
        "workflow_path": params.get("workflow_path"),
        "artifact_name": params.get("artifact_name"),
    }
    for field, expected in expected_fields.items():
        if evidence.get(field) != expected:
            raise ReleaseRetryValidationError(f"predecessor reconciliation evidence does not match {field}")
    if evidence.get("tag_message_matches") is not True or evidence.get("tag_target_sha") != params.get("target_sha"):
        raise ReleaseRetryValidationError("predecessor annotated tag does not match the requested release")
    if evidence.get("workflow_matches") is not True:
        raise ReleaseRetryValidationError("predecessor workflow identity is not verified")
    if evidence.get("run_count") != 1:
        raise ReleaseRetryValidationError("predecessor does not identify exactly one tag-push run")
    retry_mode = evidence.get("retry_mode", "rerun_failed_workflow")
    if retry_mode not in {"rerun_failed_workflow", "reuse_successful_artifact"}:
        raise ReleaseRetryValidationError("predecessor retry mode is unsupported")
    if evidence.get("failed_run_event") != "push" or evidence.get("failed_run_status") != "completed":
        raise ReleaseRetryValidationError("predecessor tag-push run is not terminal")
    if evidence.get("failed_run_ref") != f"refs/tags/{params.get('tag_name')}":
        raise ReleaseRetryValidationError("predecessor tag-push run ref does not match the independently verified release tag")
    if evidence.get("failed_run_head_sha") != params.get("target_sha"):
        raise ReleaseRetryValidationError("predecessor tag-push run SHA does not match the release target")
    artifact_count = evidence.get("artifact_count")
    expired_artifact_count = evidence.get("expired_artifact_count")
    usable_artifact_count = evidence.get("usable_artifact_count")
    if evidence.get("artifact_inventory_complete") is not True:
        raise ReleaseRetryValidationError("predecessor artifact inventory is incomplete")
    if retry_mode == "reuse_successful_artifact":
        mutation_digest = evidence.get("mutation_evidence_sha256")
        if (
            evidence.get("failed_run_conclusion") != "success"
            or evidence.get("failed_run_head_branch") != params.get("tag_name")
            or evidence.get("mutation_mode") != "no_target_mutations"
            or evidence.get("mutation_count") != 0
            or evidence.get("predecessor_terminal_status") != "failed"
            or evidence.get("predecessor_error_category") != "EXECUTOR_REJECTED"
            or evidence.get("predecessor_executor_outcome") != "failure"
            or evidence.get("predecessor_stage") != "execution"
            or evidence.get("predecessor_retryable") is not False
            or not isinstance(mutation_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", mutation_digest)
            or type(artifact_count) is not int or artifact_count != 1
            or type(expired_artifact_count) is not int or expired_artifact_count != 0
            or usable_artifact_count != 1
            or type(evidence.get("artifact_id")) is not int or evidence["artifact_id"] <= 0
            or type(evidence.get("artifact_size_in_bytes")) is not int or evidence["artifact_size_in_bytes"] <= 0
        ):
            raise ReleaseRetryValidationError("successful predecessor run lacks exact no-mutation and reusable-artifact evidence")
    else:
        if evidence.get("failed_run_conclusion") not in {"failure", "cancelled"}:
            raise ReleaseRetryValidationError("predecessor tag-push run was not a verified terminal failure or cancellation")
        if (
            type(artifact_count) is not int or artifact_count < 0 or artifact_count > 1
            or type(expired_artifact_count) is not int or expired_artifact_count != artifact_count
            or usable_artifact_count != 0
        ):
            raise ReleaseRetryValidationError("predecessor artifact inventory is incomplete or contains a usable artifact")
    if evidence.get("release_count") != 0 or evidence.get("draft_count") != 0:
        raise ReleaseRetryValidationError("predecessor already has a published or draft release")
    workflow_id = evidence.get("workflow_id")
    failed_run_id = evidence.get("failed_run_id")
    if type(workflow_id) is not int or workflow_id <= 0 or type(failed_run_id) is not int or failed_run_id <= 0:
        raise ReleaseRetryValidationError("predecessor workflow or failed run identity is invalid")
    tag_ref_sha = evidence.get("tag_ref_sha")
    if not isinstance(tag_ref_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", tag_ref_sha):
        raise ReleaseRetryValidationError("predecessor annotated tag ref identity is missing")

    return {
        "issue_number": expected_issue_number,
        "request_id": predecessor.request_id,
        "request_digest": digest,
        "repository": predecessor.repository,
        "operation": predecessor.operation,
        "idempotency_key": semantic_key,
        "tag_name": params["tag_name"],
        "target_sha": params["target_sha"],
        "workflow_id": workflow_id,
        "workflow_path": params["workflow_path"],
        "failed_run_id": failed_run_id,
        "tag_ref_sha": tag_ref_sha,
        "artifact_name": params["artifact_name"],
        "artifact_count": artifact_count,
        "expired_artifact_count": expired_artifact_count,
        "usable_artifact_count": usable_artifact_count,
        "reuse_successful_artifact": retry_mode == "reuse_successful_artifact",
        "artifact_id": evidence.get("artifact_id") if retry_mode == "reuse_successful_artifact" else None,
        "artifact_size_in_bytes": evidence.get("artifact_size_in_bytes") if retry_mode == "reuse_successful_artifact" else None,
        "reconciliation_key": str(receipt.get("reconciliation_key") or ""),
        "reconciliation_comment_id": source_comment.get("id") or source_comment.get("databaseId") or "",
    }
