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


def _comments(token: str, owner: str, name: str, issue_number: int) -> list[dict[str, Any]]:
    payload, headers = queue.api(
        token, "GET", f"/repos/{owner}/{name}/issues/{issue_number}/comments?per_page=100"
    )
    if not isinstance(payload, list) or any(not isinstance(item, dict) for item in payload):
        raise ValueError("source Issue comment inventory is malformed")
    if 'rel="next"' in headers.get("link", ""):
        raise ValueError("source Issue comment inventory exceeds the bounded single-page limit")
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
    now = int(datetime.now(timezone.utc).timestamp()) if now is None else now
    lifecycle_exclusions = " ".join(
        f'-in:comments "{marker}"' for marker in LIFECYCLE_MARKERS
    )
    query_text = (
        f'repo:{repository} is:issue is:open in:body "{REQUEST_MARKER}" '
        f"{lifecycle_exclusions}"
    )
    query = urllib.parse.urlencode({
        "q": query_text,
        "per_page": str(MAX_SEARCH_RESULTS), "sort": "created", "order": "asc",
    })
    search, _ = queue.api(token, "GET", f"/search/issues?{query}")
    items = search.get("items") if isinstance(search, dict) else None
    total = search.get("total_count") if isinstance(search, dict) else None
    if not isinstance(items, list) or type(total) is not int or total < len(items) or len(items) > MAX_SEARCH_RESULTS:
        raise ValueError("Gateway request Issue search is incomplete or malformed")

    workflow_runs, _ = queue.api(
        token, "GET", f"/repos/{owner}/{name}/actions/workflows/gateway-inbox-preview.yml/runs?per_page=100"
    )
    runs = workflow_runs.get("workflow_runs") if isinstance(workflow_runs, dict) else None
    if not isinstance(runs, list) or any(not isinstance(item, dict) for item in runs):
        raise ValueError("Gateway Preview workflow run inventory is malformed")

    scanned = 0
    dispatched: list[int] = []
    skipped: dict[str, int] = {}
    for issue in items:
        if scanned >= MAX_ISSUES_TO_INSPECT:
            break
        number = issue.get("number")
        if type(number) is not int or number <= 0:
            raise ValueError("Gateway request search returned an invalid Issue number")
        scanned += 1
        try:
            comments = _comments(token, owner, name, number)
        except (ValueError, queue.QueueAPIError, urllib.error.URLError):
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
        if scanned >= MAX_ISSUES_TO_INSPECT:
            break

    return {"scanned": scanned, "dispatched_issue_numbers": dispatched, "skipped": skipped,
            "search_total": total, "search_page_size": len(items), "inventory_complete": total == len(items)}


def main() -> int:
    result = run(os.environ.get("GH_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", ""))
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"dispatch_count={len(result['dispatched_issue_numbers'])}\n")
            handle.write(f"scanned={result['scanned']}\n")
            handle.write(f"search_total={result['search_total']}\n")
            handle.write(f"search_page_size={result['search_page_size']}\n")
            handle.write(f"inventory_complete={str(result['inventory_complete']).lower()}\n")
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
