from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway.api_contract import release_workflow_idempotency_key, request_digest as canonical_request_digest, workflow_dispatch_idempotency_key
from gateway.api_usage import ApiUsageCollector
from gateway.release_retry import ReleaseRetryValidationError, verify_release_retry_predecessor


class DuplicateValidationError(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def _search_nodes(data: dict[str, Any], key: str) -> list[dict[str, Any]]:
    search = data.get(key) or {}
    count = search.get("issueCount")
    nodes = search.get("nodes")
    if type(count) is not int or not isinstance(nodes, list):
        raise DuplicateValidationError(
            "DUPLICATE_VALIDATION_INCOMPLETE",
            "GitHub Search did not return a complete issue result.",
        )
    if count > 50 or len(nodes) > 50:
        raise DuplicateValidationError(
            "DUPLICATE_VALIDATION_LIMIT_EXCEEDED",
            "GitHub Search returned more than the bounded 50-issue duplicate-validation limit.",
        )
    if len(nodes) != count:
        raise DuplicateValidationError(
            "DUPLICATE_VALIDATION_INCOMPLETE",
            "GitHub Search returned fewer issue records than its reported result count.",
        )
    return [item for item in nodes if isinstance(item, dict)]


def _request_payload(body: Any) -> dict[str, Any] | None:
    if not isinstance(body, str) or not body.startswith("gateway-request:v1"):
        return None
    try:
        payload = json.loads(body.split("\n", 1)[1])
    except (IndexError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _request_id(body: Any) -> str | None:
    payload = _request_payload(body)
    value = payload.get("request_id") if payload else None
    return value if isinstance(value, str) else None


def validate_duplicate_request(
    response: dict[str, Any],
    *,
    current_issue: int,
    request_id: str,
    idempotency_key: str = "",
    operation: str = "",
    target_repository: str = "",
    request_digest: str = "",
    retry_of_issue_number: int = 0,
) -> dict[str, int]:
    if isinstance(response, dict):
        errors = response.get("errors")
        if isinstance(errors, list) and errors:
            error_types = sorted({
                str(error.get("type") or (error.get("extensions") or {}).get("type") or "UNKNOWN")
                for error in errors
                if isinstance(error, dict)
            })
            if not error_types:
                error_types = ["UNKNOWN"]
            raise DuplicateValidationError(
                "DUPLICATE_VALIDATION_INCOMPLETE",
                "GitHub GraphQL returned errors: " + ", ".join(error_types[:5]),
            )

    data = response.get("data") if isinstance(response, dict) else None
    if not isinstance(data, dict):
        raise DuplicateValidationError(
            "DUPLICATE_VALIDATION_INCOMPLETE",
            "GitHub Search returned no data object.",
        )

    repository = data.get("repository") or {}
    issue = repository.get("issue") or {}
    comments_connection = issue.get("comments") or {}
    comment_nodes = comments_connection.get("nodes")
    page_info = comments_connection.get("pageInfo") or {}
    if not isinstance(comment_nodes, list) or type(page_info.get("hasPreviousPage")) is not bool:
        raise DuplicateValidationError(
            "DUPLICATE_VALIDATION_INCOMPLETE",
            "The source Issue comment inventory is incomplete.",
        )
    if page_info["hasPreviousPage"]:
        raise DuplicateValidationError(
            "DUPLICATE_VALIDATION_LIMIT_EXCEEDED",
            "The source Issue has more than 50 comments; replay validation failed closed.",
        )

    for comment in comment_nodes:
        body = comment.get("body", "") if isinstance(comment, dict) else ""
        if (
            "gateway-result:v1" in str(body)
            and re.search(r"(?m)^Request: " + re.escape(request_id) + r"\s*$", str(body))
        ):
            lines = {line.partition(":")[0].strip(): line.partition(":")[2].strip()
                     for line in str(body).splitlines() if ":" in line}
            safe_release_retry = (
                operation == "rest.releases.publish_from_workflow"
                and bool(request_digest)
                and lines.get("Status") == "failed"
                and lines.get("Request digest") == request_digest
                and lines.get("Error category") in {"PRE_EXECUTION_FAILURE", "EXECUTOR_REJECTED"}
            )
            if not safe_release_retry:
                raise DuplicateValidationError(
                    "DUPLICATE_REQUEST_ID",
                    "This request already has a terminal result.",
                )

    request_nodes = _search_nodes(data, "requestMatches")
    request_matches = [
        item.get("number")
        for item in request_nodes
        if item.get("number") != current_issue
        and _request_id(item.get("body")) == request_id
    ]
    if request_matches:
        raise DuplicateValidationError(
            "DUPLICATE_REQUEST_ID",
            "This request_id is already present in another Gateway Issue.",
        )

    retry_predecessor_safe = False
    if retry_of_issue_number:
        if operation != "rest.releases.publish_from_workflow" or type(retry_of_issue_number) is not int or retry_of_issue_number <= 0:
            raise DuplicateValidationError(
                "INVALID_RELEASE_RETRY_REFERENCE",
                "retry_of_issue_number is supported only as a positive Issue number on GH-008 release requests.",
            )
        retry_issue = ((data.get("repository") or {}).get("retryIssue") or {})
        retry_comments = retry_issue.get("comments") or {}
        retry_comment_nodes = retry_comments.get("nodes")
        retry_body = retry_issue.get("body")
        retry_payload = _request_payload(retry_body)
        retry_params = retry_payload.get("params") if retry_payload else None
        retry_target = retry_payload.get("target") if retry_payload else None
        retry_request_id = retry_payload.get("request_id") if retry_payload else None
        diagnostics = {
            "issue_number_matches": retry_issue.get("number") == retry_of_issue_number,
            "issue_is_closed": retry_issue.get("state") == "CLOSED",
            "request_body_parsed": bool(retry_payload),
            "comments_complete": isinstance(retry_comment_nodes, list) and retry_comments.get("pageInfo", {}).get("hasPreviousPage") is False and retry_comments.get("pageInfo", {}).get("hasNextPage") is False,
            "operation_matches": bool(retry_payload and retry_payload.get("operation") == operation),
            "target_matches": bool(isinstance(retry_target, dict) and retry_target.get("repository") == target_repository),
            "retry_request_not_chained": bool(isinstance(retry_params, dict) and retry_params.get("retry_of_issue_number") is None),
            "comment_count": len(retry_comment_nodes) if isinstance(retry_comment_nodes, list) else 0,
            "trusted_author_count": 0,
            "result_marker_count": 0,
            "request_id_match_count": 0,
            "trusted_result_count": 0,
            "result_digest_matches": False,
            "result_is_pre_execution_failure": False,
            "mutation_evidence_empty": False,
            "target_workflow_run_absent": False,
            "idempotency_key_matches": False,
        }
        try:
            retry_digest = canonical_request_digest(retry_body) if isinstance(retry_body, str) else ""
        except (TypeError, ValueError):
            retry_digest = ""
        retry_result_matches = []
        if (
            diagnostics["issue_number_matches"]
            and diagnostics["issue_is_closed"]
            and diagnostics["request_body_parsed"]
            and diagnostics["comments_complete"]
            and diagnostics["operation_matches"]
            and diagnostics["target_matches"]
            and diagnostics["retry_request_not_chained"]
            and isinstance(retry_request_id, str)
        ):
            for comment in retry_comment_nodes:
                author = (comment.get("author") or {}).get("login") if isinstance(comment, dict) else None
                body = comment.get("body", "") if isinstance(comment, dict) else ""
                if not isinstance(body, str) or not body.startswith("gateway-result:v1"):
                    continue
                diagnostics["result_marker_count"] += 1
                if author in {"github-actions[bot]", "mojtaba-repository-automation[bot]"}:
                    diagnostics["trusted_author_count"] += 1
                else:
                    continue
                if not re.search(r"(?m)^Request: " + re.escape(retry_request_id) + r"\s*$", body):
                    continue
                diagnostics["request_id_match_count"] += 1
                lines = {
                    line.partition(":")[0].strip(): line.partition(":")[2].strip()
                    for line in body.splitlines() if ":" in line
                }
                digest_match = lines.get("Request digest") == retry_digest
                failure_match = (
                    lines.get("Status") == "failed"
                    and lines.get("Error category") in {"PRE_EXECUTION_FAILURE", "EXECUTOR_REJECTED"}
                )
                mutation_empty = lines.get("Mutation evidence") == "[]"
                target_run_absent = not lines.get("Target workflow run") and "target_workflow_run" not in body.casefold()
                diagnostics["result_digest_matches"] = diagnostics["result_digest_matches"] or digest_match
                diagnostics["result_is_pre_execution_failure"] = diagnostics["result_is_pre_execution_failure"] or failure_match
                diagnostics["mutation_evidence_empty"] = diagnostics["mutation_evidence_empty"] or mutation_empty
                diagnostics["target_workflow_run_absent"] = diagnostics["target_workflow_run_absent"] or target_run_absent
                if digest_match and failure_match and mutation_empty and target_run_absent:
                    retry_result_matches.append(body)
        diagnostics["trusted_result_count"] = len(retry_result_matches)
        retry_predecessor_key = retry_params.get("idempotency_key") if isinstance(retry_params, dict) else ""
        if not retry_predecessor_key and isinstance(retry_params, dict) and isinstance(retry_target, dict):
            try:
                retry_predecessor_key = release_workflow_idempotency_key(
                    retry_target.get("repository", ""), retry_params
                )
            except (KeyError, TypeError, ValueError):
                retry_predecessor_key = ""
        diagnostics["idempotency_key_matches"] = retry_predecessor_key == idempotency_key
        retry_receipt = None
        retry_receipt_error = ""
        if (
            diagnostics["issue_number_matches"]
            and diagnostics["issue_is_closed"]
            and diagnostics["request_body_parsed"]
            and diagnostics["comments_complete"]
            and diagnostics["operation_matches"]
            and diagnostics["target_matches"]
            and diagnostics["retry_request_not_chained"]
            and diagnostics["idempotency_key_matches"]
            and isinstance(retry_comment_nodes, list)
        ):
            try:
                retry_receipt = verify_release_retry_predecessor(
                    retry_issue,
                    retry_comment_nodes,
                    expected_issue_number=retry_of_issue_number,
                    expected_repository=target_repository,
                    expected_idempotency_key=idempotency_key,
                )
            except ReleaseRetryValidationError as exc:
                retry_receipt_error = str(exc)
        diagnostics["safe_release_retry_receipt"] = retry_receipt is not None
        diagnostics["retry_receipt_error"] = retry_receipt_error
        diagnostics["retry_failed_run_id"] = retry_receipt.get("failed_run_id") if retry_receipt else None
        legacy_pre_execution_retry = len(retry_result_matches) == 1
        retry_predecessor_safe = (
            all((
                diagnostics["issue_number_matches"],
                diagnostics["issue_is_closed"],
                diagnostics["request_body_parsed"],
                diagnostics["comments_complete"],
                diagnostics["operation_matches"],
                diagnostics["target_matches"],
                diagnostics["retry_request_not_chained"],
                diagnostics["idempotency_key_matches"],
            ))
            and (legacy_pre_execution_retry or retry_receipt is not None)
        )
        if not retry_predecessor_safe:
            raise DuplicateValidationError(
                "UNSAFE_RELEASE_RETRY_REFERENCE",
                "The referenced Issue is not a closed, exact, trusted GH-008 pre-execution failure or receipt-authorized safe release retry. "
                + json.dumps(diagnostics, sort_keys=True, separators=(",", ":")),
            )

    requires_idempotency_search = bool(idempotency_key and operation in {"bootstrap.adoption", "bootstrap.self_adoption", "workflow.dispatch", "rest.releases.publish_bundle", "rest.releases.publish_from_workflow"})
    idempotency_nodes: list[dict[str, Any]] = []
    if requires_idempotency_search:
        idempotency_nodes = _search_nodes(data, "idempotencyMatches")
        release_duplicates = []
        for item in idempotency_nodes:
            if item.get("number") == current_issue:
                continue
            payload = _request_payload(item.get("body"))
            params = payload.get("params") if payload else None
            payload_target = payload.get("target") if payload else None
            if (operation == "rest.releases.publish_from_workflow" and isinstance(params, dict)
                    and not params.get("idempotency_key") and isinstance(payload_target, dict)):
                try:
                    target_name = payload_target.get("repository")
                    if not isinstance(target_name, str):
                        raise ValueError("target repository is missing")
                    params["idempotency_key"] = release_workflow_idempotency_key(target_name, params)
                except (KeyError, TypeError, ValueError):
                    params["idempotency_key"] = ""
            if operation == "workflow.dispatch" and isinstance(params, dict) and isinstance(payload_target, dict):
                try:
                    params["idempotency_key"] = workflow_dispatch_idempotency_key(payload)
                except (KeyError, TypeError, ValueError):
                    params["idempotency_key"] = ""
            same_target = (
                operation not in {"workflow.dispatch", "rest.releases.publish_bundle", "rest.releases.publish_from_workflow"}
                or not target_repository
                or (isinstance(payload_target, dict)
                    and payload_target.get("repository") == target_repository)
            )
            matches_key = (
                payload and payload.get("operation") == operation and isinstance(params, dict)
                and same_target
                and ((operation == "workflow.dispatch" and params.get("idempotency_key") == idempotency_key)
                     or (operation in {"bootstrap.adoption", "bootstrap.self_adoption"}
                         and params.get("operation") in {"apply", "template_update_apply"}
                         and params.get("idempotency_key") == idempotency_key)
                     or (operation == "rest.releases.publish_bundle"
                         and params.get("idempotency_key") == idempotency_key)
                     or (operation == "rest.releases.publish_from_workflow"
                         and params.get("idempotency_key") == idempotency_key))
            )
            if matches_key and operation == "rest.releases.publish_from_workflow":
                release_duplicates.append(item)
            elif matches_key:
                raise DuplicateValidationError(
                    "DUPLICATE_IDEMPOTENCY_KEY",
                    "This idempotency_key is already present on another Gateway request.",
                )
        if operation == "rest.releases.publish_from_workflow":
            duplicate_numbers = [item.get("number") for item in release_duplicates]
            if release_duplicates and not (
                retry_predecessor_safe
                and len(release_duplicates) == 1
                and duplicate_numbers == [retry_of_issue_number]
            ):
                raise DuplicateValidationError(
                    "DUPLICATE_IDEMPOTENCY_KEY",
                    "This release idempotency key is already claimed by another request without an exact safe-retry authorization.",
                )
            if retry_of_issue_number and (
                len(release_duplicates) != 1 or duplicate_numbers != [retry_of_issue_number]
            ):
                raise DuplicateValidationError(
                    "RELEASE_RETRY_PREDECESSOR_NOT_FOUND",
                    "retry_of_issue_number must identify the unique existing request with this exact release idempotency key.",
                )

    rate_limit = data.get("rateLimit") or {}
    return {
        "request_matches": len(request_nodes),
        "idempotency_matches": len(idempotency_nodes),
        "comments": len(comment_nodes),
        "graphql_requests": 1,
        "graphql_searches": 1 + int(requires_idempotency_search),
        "idempotency_searches": int(requires_idempotency_search),
        "graphql_cost": rate_limit.get("cost") if type(rate_limit.get("cost")) is int else -1,
        "graphql_remaining": rate_limit.get("remaining") if type(rate_limit.get("remaining")) is int else -1,
        "graphql_reset_at": rate_limit.get("resetAt") if isinstance(rate_limit.get("resetAt"), str) else "",
    }



def write_duplicate_validation_usage(
    response: dict[str, Any], metrics: dict[str, int | str], elapsed_ms: int, path: str | Path
) -> bool:
    """Write one sanitized schema-v4 record for the measured Preview GraphQL request."""
    if type(elapsed_ms) is not int or elapsed_ms < 0:
        raise ValueError("GraphQL request elapsed time must be a non-negative integer")
    data = response.get("data") if isinstance(response, dict) else None
    rate_limit = data.get("rateLimit") if isinstance(data, dict) else None
    if not isinstance(rate_limit, dict):
        raise ValueError("GraphQL rate-limit observation is missing")
    collector = ApiUsageCollector(
        "gateway.inbox.preview.duplicate_validation", "GH-001",
        "duplicate_validation_with_idempotency" if metrics.get("idempotency_searches", 0) else "duplicate_validation_request_only"
    )
    cost = metrics.get("graphql_cost")
    collector.record(
        credential_kind="job_token", api_family="graphql", method="POST", endpoint="/graphql",
        status_code=200, elapsed_ms=elapsed_ms,
        headers={"X-RateLimit-Resource": "graphql"},
        rate_limit_cost=cost if type(cost) is int and cost >= 0 else None,
    )
    snapshot = collector.snapshot()
    remaining = rate_limit.get("remaining")
    reset_at = rate_limit.get("resetAt")
    rate_snapshot: dict[str, Any] = {
        "credential_kind": "job_token", "resource_class": "graphql_points",
        "resource": "graphql", "observed_at_epoch": int(time.time()),
        "secondary_rate_limit": False,
    }
    if type(remaining) is int and remaining >= 0:
        rate_snapshot["remaining"] = str(remaining)
        rate_snapshot["remaining_units"] = remaining
    if isinstance(reset_at, str):
        try:
            reset_epoch = int(datetime.fromisoformat(reset_at.replace("Z", "+00:00")).timestamp())
        except ValueError:
            reset_epoch = None
        if reset_epoch is not None:
            rate_snapshot["reset"] = str(reset_epoch)
            rate_snapshot["reset_at_epoch"] = reset_epoch
    snapshot["rate_limits"] = [rate_snapshot]
    try:
        Path(path).write_text(
            json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
        return True
    except OSError:
        return False


def main() -> int:
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser()
    parser.add_argument("--response-file", required=True)
    parser.add_argument("--current-issue", required=True, type=int)
    parser.add_argument("--request-id", required=True)
    parser.add_argument("--idempotency-key", default="")
    parser.add_argument("--operation", default="")
    parser.add_argument("--target-repository", default="")
    parser.add_argument("--request-digest", default="")
    parser.add_argument("--retry-of-issue-number", type=int, default=0)
    parser.add_argument("--elapsed-ms", type=int)
    parser.add_argument("--usage-file")
    args = parser.parse_args()
    response = json.loads(Path(args.response_file).read_text(encoding="utf-8"))
    try:
        metrics = validate_duplicate_request(
            response,
            current_issue=args.current_issue,
            request_id=args.request_id,
            idempotency_key=args.idempotency_key,
            operation=args.operation,
            target_repository=args.target_repository,
            request_digest=args.request_digest,
            retry_of_issue_number=args.retry_of_issue_number,
        )
    except DuplicateValidationError as exc:
        output_path = os.environ.get("GITHUB_OUTPUT")
        if output_path:
            with open(output_path, "a", encoding="utf-8") as output:
                output.write("error_stage=request_validation\n")
                output.write("error_field=request_id\n")
                output.write(f"error_code={exc.code}\n")
                output.write(f"error_message={str(exc)}\n")
        raise SystemExit(str(exc))
    if args.usage_file:
        if args.elapsed_ms is None:
            raise SystemExit("--usage-file requires --elapsed-ms measured around the GraphQL HTTP request")
        write_duplicate_validation_usage(response, metrics, args.elapsed_ms, args.usage_file)
    print("Duplicate request and idempotency admission checks passed.")
    print(" ".join(f"{key}={value}" for key, value in metrics.items()))
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as output:
            for key, value in metrics.items():
                output.write(f"{key}={value}\n")
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as summary:
            summary.write("### Duplicate validation metrics\n\n")
            summary.write("| Metric | Value |\n|---|---:|\n")
            for key, value in metrics.items():
                summary.write(f"| {key} | {value} |\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
