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

from gateway.api_contract import release_workflow_idempotency_key
from gateway.api_usage import ApiUsageCollector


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

    requires_idempotency_search = bool(idempotency_key and operation in {"bootstrap.adoption", "bootstrap.self_adoption", "workflow.dispatch", "rest.releases.publish_bundle", "rest.releases.publish_from_workflow"})
    idempotency_nodes: list[dict[str, Any]] = []
    if requires_idempotency_search:
        idempotency_nodes = _search_nodes(data, "idempotencyMatches")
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
            same_target = (
                operation not in {"workflow.dispatch", "rest.releases.publish_bundle", "rest.releases.publish_from_workflow"}
                or not target_repository
                or (isinstance(payload_target, dict)
                    and payload_target.get("repository") == target_repository)
            )
            if (payload and payload.get("operation") == operation and isinstance(params, dict)
                    and same_target
                    and ((operation == "workflow.dispatch" and params.get("idempotency_key") == idempotency_key)
                         or (operation in {"bootstrap.adoption", "bootstrap.self_adoption"}
                             and params.get("operation") in {"apply", "template_update_apply"}
                             and params.get("idempotency_key") == idempotency_key)
                         or (operation == "rest.releases.publish_bundle"
                             and params.get("idempotency_key") == idempotency_key)
                         or (operation == "rest.releases.publish_from_workflow"
                             and params.get("idempotency_key") == idempotency_key))):
                raise DuplicateValidationError(
                    "DUPLICATE_IDEMPOTENCY_KEY",
                    "This idempotency_key is already present on another Gateway request.",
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
