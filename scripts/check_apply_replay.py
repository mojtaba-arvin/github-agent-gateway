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


def parse_terminal_result(body: str, request_id: str) -> dict[str, str]:
    match = re.search(r"(?m)^Request: " + re.escape(request_id) + r"\s*$", body)
    if not match:
        raise RuntimeError("terminal result marker does not match its request; replay state is ambiguous")
    fields: dict[str, str] = {}
    for line in body.splitlines():
        if ": " in line:
            name, value = line.split(": ", 1)
            fields[name] = value
    if fields.get("Status") != "failed":
        return fields
    if not fields.get("Error category"):
        raise RuntimeError("terminal failure result omitted its error category; replay state is ambiguous")
    return fields


def fetch_workflow_run_jobs(repository: str, run_id: int) -> list[dict[str, Any]]:
    try:
        completed = subprocess.run(
            [
                "gh", "api", "--paginate", "--slurp",
                f"repos/{repository}/actions/runs/{run_id}/jobs?per_page=100",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        pages = json.loads(completed.stdout)
    except (OSError, subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        raise RuntimeError("could not verify the prior Apply workflow run; fail closed") from exc
    if not isinstance(pages, list) or any(not isinstance(page, dict) for page in pages):
        raise RuntimeError("invalid prior Apply workflow jobs response; fail closed")
    jobs = []
    for page in pages:
        page_jobs = page.get("jobs")
        if not isinstance(page_jobs, list):
            raise RuntimeError("prior Apply workflow jobs response omitted jobs; fail closed")
        jobs.extend(job for job in page_jobs if isinstance(job, dict))
    return jobs


def proves_executor_skipped(
    fields: dict[str, str],
    issue_number: int,
    request_id: str,
    repository: str,
    jobs_fetcher=fetch_workflow_run_jobs,
) -> bool:
    run_url = fields.get("Workflow run", "")
    expected_prefix = f"https://github.com/{repository}/actions/runs/"
    if not run_url.startswith(expected_prefix):
        raise RuntimeError("pre-execution result has no exact Gateway workflow run URL; fail closed")
    run_id_text = run_url[len(expected_prefix):]
    if not run_id_text.isdigit() or run_url != expected_prefix + run_id_text:
        raise RuntimeError("pre-execution result workflow run URL is malformed; fail closed")
    jobs = jobs_fetcher(repository, int(run_id_text))
    expected_fragment = f"({issue_number}, {request_id},"
    matches = [
        job for job in jobs
        if isinstance(job.get("name"), str)
        and job["name"].startswith("apply (")
        and expected_fragment in job["name"]
        and job["name"].endswith("/ execute")
    ]
    if len(matches) != 1:
        raise RuntimeError("could not uniquely correlate the prior Apply job; fail closed")
    steps = matches[0].get("steps")
    if not isinstance(steps, list):
        raise RuntimeError("prior Apply job omitted step outcomes; fail closed")
    executor_steps = [
        step for step in steps
        if isinstance(step, dict)
        and step.get("name") == "Execute only the registered GitHub API operation"
    ]
    if (
        matches[0].get("status") != "completed"
        or matches[0].get("conclusion") != "failure"
        or len(executor_steps) != 1
        or executor_steps[0].get("status") != "completed"
        or executor_steps[0].get("conclusion") != "skipped"
    ):
        raise RuntimeError("prior Apply job does not prove the executor was skipped; fail closed")
    return True


def has_queue_admission(
    comments: list[dict[str, Any]],
    request_id: str,
    issue_number: int | None = None,
    repository: str | None = None,
    jobs_fetcher=fetch_workflow_run_jobs,
) -> bool:
    queue_admitted = False
    terminal_results: list[dict[str, str]] = []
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
            queue_admitted = True
        else:
            terminal_results.append(parse_terminal_result(body, request_id))
    if terminal_results:
        safe_pre_executor_failures = [
            result for result in terminal_results
            if result.get("Status") == "failed"
            and result.get("Error category") == "PRE_EXECUTION_FAILURE"
        ]
        if len(safe_pre_executor_failures) == len(terminal_results):
            for result in safe_pre_executor_failures:
                outcome = result.get("Executor outcome")
                if outcome == "skipped":
                    continue
                if outcome is None and issue_number is not None and repository is not None:
                    proves_executor_skipped(
                        result, issue_number, request_id, repository, jobs_fetcher
                    )
                    continue
                raise RuntimeError("pre-execution failure does not prove the executor was skipped; fail closed")
            return False
        return True
    return queue_admitted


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
        if has_queue_admission(comments, request_id, number, repository):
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
