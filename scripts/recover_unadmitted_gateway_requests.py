"""Recover valid Gateway request Issues whose Preview event never admitted them."""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import process_gateway_queue as queue

REQUEST_MARKER = "gateway-request:v1"
LIFECYCLE_MARKERS = ("gateway-queue:v1", "gateway-preview:v1", "gateway-inbox:v1", "gateway-result:v1")
RECOVERY_MARKER = "gateway-preview-recovery:v1"
FINAL_LABELS = {"gateway-result-unconfirmed", "gateway-manual-review", "gateway-reconciliation-required"}
MAX_SEARCH_RESULTS = 25
MAX_ISSUES_TO_INSPECT = 25
MAX_COMMENT_PAGES = 4
MAX_COMMENTS_PER_ISSUE = 100
MAX_RECOVERY_DISPATCHES_PER_RUN = 3
MAX_RECOVERY_ATTEMPTS_PER_ISSUE = 3
MIN_ISSUE_AGE_SECONDS = 600
RETRY_DELAY_SECONDS = 900


def parse_marker(body: Any) -> dict[str, Any] | None:
    if not isinstance(body, str) or not body.startswith(RECOVERY_MARKER + "\n"):
        return None
    try:
        value = json.loads(body.split("\n", 1)[1])
    except (IndexError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def latest_recovery_record(comments: list[dict[str, Any]]) -> dict[str, Any] | None:
    for comment in reversed(comments):
        record = parse_marker(comment.get("body"))
        if record is not None:
            return record
    return None


def should_recover_issue(issue: dict[str, Any], comments: list[dict[str, Any]], now: int) -> tuple[bool, str]:
    if issue.get("pull_request") or issue.get("state") != "open":
        return False, "not_an_open_issue"
    body = issue.get("body")
    if not isinstance(body, str) or not body.startswith(REQUEST_MARKER + "\n"):
        return False, "not_a_canonical_request"
    try:
        payload = json.loads(body.split("\n", 1)[1])
    except (IndexError, json.JSONDecodeError):
        return False, "malformed_request_body"
    if not isinstance(payload, dict) or not isinstance(payload.get("request_id"), str) or not payload["request_id"]:
        return False, "malformed_request_identity"
    labels = {item.get("name") for item in issue.get("labels", []) if isinstance(item, dict)}
    if labels & FINAL_LABELS:
        return False, "finalized_or_manual_review"
    try:
        created = queue.epoch(issue.get("created_at", ""))
    except Exception:
        return False, "invalid_creation_time"
    if now - created < MIN_ISSUE_AGE_SECONDS:
        return False, "too_recent"
    if any(isinstance(comment.get("body"), str) and comment["body"].startswith(LIFECYCLE_MARKERS)
           for comment in comments):
        return False, "already_has_preview_or_lifecycle_marker"
    previous = latest_recovery_record(comments)
    if previous:
        attempts = previous.get("attempt")
        last_attempt = previous.get("last_attempt_at")
        if type(attempts) is not int or attempts < 1:
            return False, "recovery_record_corrupt"
        if attempts >= MAX_RECOVERY_ATTEMPTS_PER_ISSUE:
            return True, "recovery_attempt_limit"
        if not isinstance(last_attempt, str):
            return False, "recovery_record_missing_timestamp"
        if now - queue.epoch(last_attempt) < RETRY_DELAY_SECONDS:
            return False, "recovery_backoff"
    return True, "eligible"


def _comments(
    token: str, owner: str, name: str, issue_number: int, repository_id: str
) -> list[dict[str, Any]]:
    payload, complete = queue.bounded_pages(
        token,
        f"/repos/{owner}/{name}/issues/{issue_number}/comments?per_page=25",
        f"{owner}/{name}",
        repository_id,
        max_pages=MAX_COMMENT_PAGES,
        max_records=MAX_COMMENTS_PER_ISSUE,
    )
    if not complete:
        raise ValueError("source Issue comment inventory is incomplete")
    if any(not isinstance(item, dict) for item in payload):
        raise ValueError("source Issue comment inventory is malformed")
    return payload

def _append_comment(token: str, owner: str, name: str, issue_number: int, body: str) -> None:
    queue.api(token, "POST", f"/repos/{owner}/{name}/issues/{issue_number}/comments", {"body": body})


def _add_manual_review(token: str, owner: str, name: str, issue_number: int, reason: str, now: int) -> None:
    record = {
        "issue_number": issue_number, "status": "manual_review", "reason": reason,
        "observed_at": datetime.fromtimestamp(now, timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    }
    _append_comment(token, owner, name, issue_number,
                    "gateway-inbox:v1\n" + json.dumps(record, sort_keys=True, indent=2))
    queue.api(token, "POST", f"/repos/{owner}/{name}/issues/{issue_number}/labels",
              {"labels": ["gateway-reconciliation-required"]})


def run(token: str, repository: str, now: int | None = None) -> dict[str, Any]:
    if not token or "/" not in repository:
        raise ValueError("Gateway token and repository are required")
    owner, name = repository.split("/", 1)
    repository_id = os.environ.get("GATEWAY_REPOSITORY_ID", "")
    now = int(datetime.now(timezone.utc).timestamp()) if now is None else now

    lifecycle_exclusions = " ".join(
        f'-in:comments "{marker}"' for marker in LIFECYCLE_MARKERS
    )
    label_exclusions = " ".join(f"-label:{label}" for label in sorted(FINAL_LABELS))
    query_text = (
        f'repo:{repository} is:issue is:open in:body "{REQUEST_MARKER}" '
        f"{lifecycle_exclusions} {label_exclusions} sort:created-asc"
    )
    graphql_query = (
        "query($q: String!, $first: Int!) { "
        "search(query: $q, type: ISSUE, first: $first) { "
        "issueCount pageInfo { hasNextPage } "
        "nodes { ... on Issue { number labels(first: 20) { nodes { name } } } } "
        "} }"
    )
    graphql_variables = json.dumps(
        {"q": query_text, "first": MAX_SEARCH_RESULTS},
        separators=(",", ":"),
    )
    graphql_path = "/graphql?" + urllib.parse.urlencode({
        "query": graphql_query,
        "variables": graphql_variables,
    })
    search_payload, _ = queue.api(token, "GET", graphql_path)
    if not isinstance(search_payload, dict) or search_payload.get("errors"):
        raise ValueError("Gateway request metadata search failed")
    search = (search_payload.get("data") or {}).get("search")
    metadata_items = search.get("nodes") if isinstance(search, dict) else None
    total = search.get("issueCount") if isinstance(search, dict) else None
    page_info = search.get("pageInfo") if isinstance(search, dict) else None
    has_next_page = page_info.get("hasNextPage") if isinstance(page_info, dict) else None
    if (
        not isinstance(metadata_items, list)
        or type(total) is not int
        or total < len(metadata_items)
        or len(metadata_items) > MAX_SEARCH_RESULTS
        or type(has_next_page) is not bool
        or any(not isinstance(item, dict) for item in metadata_items)
    ):
        raise ValueError("Gateway request metadata inventory is incomplete or malformed")

    runs: list[dict[str, Any]] = []
    for status in ("queued", "in_progress"):
        workflow_payload, workflow_headers = queue.api(
            token,
            "GET",
            f"/repos/{owner}/{name}/actions/workflows/gateway-inbox-preview.yml/runs?status={status}&per_page=25",
        )
        workflow_runs = workflow_payload.get("workflow_runs") if isinstance(workflow_payload, dict) else None
        workflow_total = workflow_payload.get("total_count") if isinstance(workflow_payload, dict) else None
        if (
            not isinstance(workflow_runs, list)
            or any(not isinstance(item, dict) for item in workflow_runs)
            or type(workflow_total) is not int
            or workflow_total < len(workflow_runs)
            or len(workflow_runs) > 25
            or 'rel="next"' in workflow_headers.get("link", "")
        ):
            raise ValueError("Gateway Preview workflow run inventory is incomplete or malformed")
        runs.extend(workflow_runs)

    scanned = 0
    dispatched: list[int] = []
    skipped: dict[str, int] = {}
    comment_inventory_complete = True
    for metadata in metadata_items[:MAX_ISSUES_TO_INSPECT]:
        number = metadata.get("number")
        if type(number) is not int or number <= 0:
            raise ValueError("Gateway request metadata search returned an invalid Issue number")
        scanned += 1
        metadata_labels = (metadata.get("labels") or {}).get("nodes", [])
        labels = {
            label.get("name") for label in metadata_labels
            if isinstance(label, dict) and isinstance(label.get("name"), str)
        }
        if labels & FINAL_LABELS:
            skipped["finalized_or_manual_review"] = skipped.get("finalized_or_manual_review", 0) + 1
            continue
        try:
            issue, _ = queue.api(token, "GET", f"/repos/{owner}/{name}/issues/{number}")
        except queue.QueueAPIError as error:
            if error.status == 404:
                queue.mark_handled_http_error(error, 404)
                skipped["issue_disappeared"] = skipped.get("issue_disappeared", 0) + 1
                continue
            raise
        if not isinstance(issue, dict) or issue.get("number") != number:
            raise ValueError("Gateway request Issue detail is malformed")
        try:
            comments = _comments(token, owner, name, number, repository_id)
        except (ValueError, queue.QueueAPIError, urllib.error.URLError):
            comment_inventory_complete = False
            skipped["comment_inventory_unavailable"] = skipped.get("comment_inventory_unavailable", 0) + 1
            continue
        eligible, reason = should_recover_issue(issue, comments, now)
        if not eligible:
            skipped[reason] = skipped.get(reason, 0) + 1
            continue
        previous = latest_recovery_record(comments)
        attempt = int(previous["attempt"]) + 1 if previous else 1
        if reason == "recovery_attempt_limit" or attempt > MAX_RECOVERY_ATTEMPTS_PER_ISSUE:
            _add_manual_review(token, owner, name, number, "automatic Preview recovery attempt limit reached", now)
            skipped["recovery_attempt_limit"] = skipped.get("recovery_attempt_limit", 0) + 1
            continue
        active_run = any(
            item.get("status") in {"queued", "in_progress"}
            and str(item.get("name") or "").endswith(f"issue-{number}")
            for item in runs
        )
        if active_run:
            skipped["preview_run_active"] = skipped.get("preview_run_active", 0) + 1
            continue

        queue.api(token, "POST",
                  f"/repos/{owner}/{name}/actions/workflows/gateway-inbox-preview.yml/dispatches",
                  {"ref": "main", "inputs": {"issue_number": str(number)}})
        record = {
            "issue_number": number,
            "request_id": json.loads(issue["body"].split("\n", 1)[1]).get("request_id", ""),
            "attempt": attempt,
            "status": "dispatch_accepted",
            "last_attempt_at": datetime.fromtimestamp(now, timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "recovery_run_id": os.environ.get("GITHUB_RUN_ID", ""),
        }
        _append_comment(token, owner, name, number,
                        RECOVERY_MARKER + "\n" + json.dumps(record, sort_keys=True, indent=2))
        dispatched.append(number)
        if len(dispatched) >= MAX_RECOVERY_DISPATCHES_PER_RUN:
            break

    inventory_complete = (
        total == len(metadata_items)
        and scanned >= total
        and not has_next_page
        and comment_inventory_complete
    )
    return {
        "scanned": scanned,
        "dispatched_issue_numbers": dispatched,
        "skipped": skipped,
        "search_total": total,
        "search_page_size": len(metadata_items),
        "search_has_next_page": has_next_page,
        "comment_inventory_complete": comment_inventory_complete,
        "inventory_complete": inventory_complete,
    }


def main() -> int:
    result = run(os.environ.get("GH_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", ""))
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"dispatch_count={len(result['dispatched_issue_numbers'])}\n")
            handle.write(f"scanned={result['scanned']}\n")
            handle.write(f"search_total={result['search_total']}\n")
            handle.write(f"search_page_size={result['search_page_size']}\n")
            handle.write(f"search_has_next_page={str(result['search_has_next_page']).lower()}\n")
            handle.write(f"comment_inventory_complete={str(result['comment_inventory_complete']).lower()}\n")
            handle.write(f"inventory_complete={str(result['inventory_complete']).lower()}\n")
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
