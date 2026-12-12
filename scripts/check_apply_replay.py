"""Fail-closed replay guard for Bootstrap Apply idempotency keys."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path
from typing import Any

MAX_CANDIDATE_ISSUES = 25
QUEUE_MARKER = "gateway-queue:v1"
RESULT_MARKER = "gateway-result:v1"


def parse_apply_request(body: Any) -> dict[str, Any] | None:
    if not isinstance(body, str) or not body.startswith("gateway-request:v1"):
        return None
    try:
        payload = json.loads(body.split("\n", 1)[1])
    except (IndexError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    params = payload.get("params")
    if (
        payload.get("operation") not in {"bootstrap.adoption", "bootstrap.self_adoption"}
        or not isinstance(params, dict)
        or params.get("operation") not in {"apply", "template_update_apply"}
    ):
        return None
    return payload


def matching_prior_requests(
    issues: list[dict[str, Any]], current_issue: int, idempotency_key: str
) -> list[dict[str, Any]]:
    matches = []
    for issue in issues:
        if issue.get("number") == current_issue or "pull_request" in issue:
            continue
        payload = parse_apply_request(issue.get("body"))
        if payload and payload.get("params", {}).get("idempotency_key") == idempotency_key:
            matches.append(issue)
    if len(matches) > MAX_CANDIDATE_ISSUES:
        raise RuntimeError("too many prior requests share this idempotency key; manual review required")
    return matches


def has_queue_admission(comments: list[dict[str, Any]], request_id: str) -> bool:
    for comment in comments:
        body = comment.get("body")
        if not isinstance(body, str) or not body.startswith((QUEUE_MARKER, RESULT_MARKER)):
            continue
        user = comment.get("user")
        if not isinstance(user, dict) or not isinstance(user.get("login"), str):
            raise RuntimeError("lifecycle marker author is missing; replay state is ambiguous")
        if user.get("login") != "github-actions[bot]":
            continue
        if body.startswith(QUEUE_MARKER):
            try:
                marker = json.loads(body.split("\n", 1)[1])
            except (IndexError, json.JSONDecodeError) as exc:
                raise RuntimeError("malformed queue admission marker; replay state is ambiguous") from exc
            if not isinstance(marker, dict) or marker.get("request_id") != request_id:
                raise RuntimeError("queue admission marker does not match its request; replay state is ambiguous")
            return True
        if body.startswith(RESULT_MARKER):
            match = re.search(r"(?m)^Request: " + re.escape(request_id) + r"\s*$", body)
            if not match:
                raise RuntimeError("terminal result marker does not match its request; replay state is ambiguous")
            return True
    return False


def fetch_issue_comments(repository: str, issue_number: int) -> list[dict[str, Any]]:
    try:
        completed = subprocess.run(
            [
                "gh", "api", "--paginate", "--slurp",
                f"repos/{repository}/issues/{issue_number}/comments?per_page=100",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        pages = json.loads(completed.stdout)
    except (OSError, subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            f"could not establish replay state for prior Issue #{issue_number}; fail closed"
        ) from exc
    if not isinstance(pages, list) or any(not isinstance(page, list) for page in pages):
        raise RuntimeError(f"invalid comments response for prior Issue #{issue_number}; fail closed")
    return [comment for page in pages for comment in page if isinstance(comment, dict)]


def check_replay(
    issues: list[dict[str, Any]],
    current_issue: int,
    idempotency_key: str,
    repository: str,
    comments_fetcher=fetch_issue_comments,
) -> int:
    prior_requests = matching_prior_requests(issues, current_issue, idempotency_key)
    for issue in prior_requests:
        number = issue.get("number")
        payload = parse_apply_request(issue.get("body"))
        request_id = payload.get("request_id") if payload else None
        if not isinstance(number, int) or not isinstance(request_id, str) or not request_id:
            raise RuntimeError("prior matching request is malformed; replay state is ambiguous")
        comments = comments_fetcher(repository, number)
        if has_queue_admission(comments, request_id):
            raise RuntimeError(
                f"BOOTSTRAP_APPLY_REPLAY_REJECTED: idempotency_key was admitted on Issue #{number}"
            )
    return len(prior_requests)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--issues-file", required=True)
    parser.add_argument("--current-issue", required=True, type=int)
    parser.add_argument("--idempotency-key", required=True)
    parser.add_argument("--repository", required=True)
    args = parser.parse_args()
    pages = json.loads(Path(args.issues_file).read_text(encoding="utf-8"))
    if not isinstance(pages, list) or any(not isinstance(page, list) for page in pages):
        raise SystemExit("invalid repository Issues response; fail closed")
    issues = [issue for page in pages for issue in page if isinstance(issue, dict)]
    try:
        comment_reads = check_replay(issues, args.current_issue, args.idempotency_key, args.repository)
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc
    print(
        "Apply replay guard: "
        f"prior_candidates_checked={comment_reads} prior_issue_comment_reads={comment_reads}"
    )
    print("No prior Apply request with this idempotency key reached queue admission.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
