"""Safely reconcile stale queued Actions runs before waking the durable Gateway queue."""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import process_gateway_queue as queue
from gateway.api_usage import ApiUsageCollector, capture_api_usage
from gateway.api_cli import write_usage_artifact


MAX_WORKFLOW_RUN_PAGES = 10
WORKFLOW_RUN_PAGE_SIZE = 100


def _workflow_runs_once(token: str, owner: str, name: str, workflow_id: int, status: str) -> list[dict[str, Any]]:
    repository = f"{owner}/{name}"
    path = (
        f"/repos/{owner}/{name}/actions/workflows/{workflow_id}/runs"
        f"?status={status}&per_page={WORKFLOW_RUN_PAGE_SIZE}"
    )
    expected_prefix = f"/repos/{owner}/{name}/actions/workflows/{workflow_id}/runs?"
    expected_total: int | None = None
    result: list[dict[str, Any]] = []
    seen_ids: set[int] = set()

    for _ in range(MAX_WORKFLOW_RUN_PAGES):
        payload, headers = queue.api(token, "GET", path)
        runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
        total = payload.get("total_count") if isinstance(payload, dict) else None
        if (
            not isinstance(runs, list)
            or any(not isinstance(run, dict) for run in runs)
            or type(total) is not int
            or total < 0
            or len(runs) > WORKFLOW_RUN_PAGE_SIZE
        ):
            raise ValueError("durable Apply workflow run inventory is malformed")
        if expected_total is None:
            expected_total = total
        elif total != expected_total:
            raise ValueError("durable Apply workflow run inventory changed during pagination")

        for run in runs:
            run_id = run.get("id")
            if type(run_id) is not int or run_id <= 0 or run_id in seen_ids:
                raise ValueError("durable Apply workflow run inventory contains an invalid or duplicate run")
            seen_ids.add(run_id)
        result.extend(runs)
        if len(result) > expected_total:
            raise ValueError("durable Apply workflow run inventory exceeded its reported total")
        if len(result) == expected_total:
            return result

        next_path = queue.next_page_path(
            headers.get("link", ""), repository, "0"
        )
        if not next_path:
            # GitHub's total_count on status-filtered workflow-run queries can describe
            # the workflow's full history rather than the filtered set. Treat a short
            # page as complete; only synthesize a cursor when the page is full.
            if len(runs) < WORKFLOW_RUN_PAGE_SIZE:
                if not runs and len(result) >= WORKFLOW_RUN_PAGE_SIZE:
                    raise ValueError("durable Apply workflow run inventory made no progress")
                return result
            parsed = urllib.parse.urlparse(path)
            query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            try:
                current_page = int(query.get("page", ["1"])[0])
            except (TypeError, ValueError):
                raise ValueError("durable Apply workflow run inventory has an invalid page cursor")
            if current_page < 1:
                raise ValueError("durable Apply workflow run inventory has an invalid page cursor")
            query["page"] = [str(current_page + 1)]
            next_path = parsed.path + "?" + urllib.parse.urlencode(query, doseq=True)
        if not next_path.startswith(expected_prefix):
            raise ValueError("durable Apply workflow pagination escaped the exact workflow")
        path = next_path

    raise ValueError("durable Apply workflow run inventory exceeded the pagination limit")


def _workflow_runs(token: str, owner: str, name: str, workflow_id: int, status: str) -> list[dict[str, Any]]:
    """Retry a transiently inconsistent exact-workflow inventory from page one."""
    retryable = (
        "durable Apply workflow run inventory made no progress",
        "durable Apply workflow run inventory changed during pagination",
        "durable Apply workflow run inventory is incomplete",
    )
    for attempt in range(2):
        try:
            return _workflow_runs_once(token, owner, name, workflow_id, status)
        except ValueError as exc:
            if attempt != 0 or not any(reason in str(exc) for reason in retryable):
                raise
            time.sleep(0.25)
    raise AssertionError("unreachable workflow inventory retry state")


def cancel_stale_queue_worker(
    token: str,
    owner: str,
    name: str,
    workflow_id: int,
    run: dict[str, Any],
    now: int,
) -> str:
    """Cancel only an unassigned stale run of the exact durable queue workflow.

    A 409 from the normal cancel endpoint is revalidated with an exact run read-back
    and a second zero-job inventory. Only then is force-cancel used as a last resort.
    This helper is intentionally not used for target-repository workflow runs.
    """
    run_id = run.get("id")
    current_run_id = os.environ.get("GITHUB_RUN_ID", "").strip()
    if (
        type(run_id) is not int
        or run_id <= 0
        or run.get("workflow_id") != workflow_id
        or run.get("path") != ".github/workflows/gateway-inbox-queue.yml"
        or run.get("event") not in {"workflow_dispatch", "schedule"}
        or run.get("head_branch") != "main"
        or run.get("status") != "queued"
        or (current_run_id.isdigit() and run_id == int(current_run_id))
    ):
        return "not_exact_queue_worker"

    created_at = run.get("created_at")
    if not isinstance(created_at, str) or now - queue.epoch(created_at) < queue.STALE_QUEUED_RUN_AGE_SECONDS:
        return "recent_or_unknown_age"

    identity = ("workflow_id", "path", "event", "head_branch", "created_at")

    def read_zero_jobs() -> bool:
        payload, _ = queue.api(
            token, "GET", f"/repos/{owner}/{name}/actions/runs/{run_id}/jobs?per_page=100"
        )
        jobs = payload.get("jobs") if isinstance(payload, dict) else None
        total = payload.get("total_count") if isinstance(payload, dict) else None
        if not isinstance(jobs, list) or type(total) is not int or total != len(jobs):
            raise ValueError("stale queue worker job inventory is incomplete")
        return not jobs

    def read_unchanged_queued_run() -> bool:
        live, _ = queue.api(token, "GET", f"/repos/{owner}/{name}/actions/runs/{run_id}")
        return (
            live.get("status") == "queued"
            and all(live.get(key) == run.get(key) for key in identity)
            and now - queue.epoch(str(live.get("created_at") or "")) >= queue.STALE_QUEUED_RUN_AGE_SECONDS
        )

    if not read_zero_jobs():
        return "assigned_jobs"
    if not read_unchanged_queued_run():
        return "state_changed"

    force_cancel = False
    try:
        queue.api(token, "POST", f"/repos/{owner}/{name}/actions/runs/{run_id}/cancel")
    except queue.QueueAPIError as exc:
        if exc.status != 409:
            raise
        # The standard endpoint did not cancel this stale queued run. Revalidate
        # exact identity and zero assigned jobs before the documented last-resort path.
        latest, _ = queue.api(token, "GET", f"/repos/{owner}/{name}/actions/runs/{run_id}")
        if latest.get("status") == "completed":
            return "terminal_race"
        if latest.get("status") != "queued" or any(latest.get(key) != run.get(key) for key in identity):
            return "state_changed"
        if not read_zero_jobs():
            return "assigned_jobs"
        force_cancel = True

    if force_cancel:
        try:
            queue.api(token, "POST", f"/repos/{owner}/{name}/actions/runs/{run_id}/force-cancel")
        except queue.QueueAPIError as exc:
            if exc.status != 409:
                raise
            latest, _ = queue.api(token, "GET", f"/repos/{owner}/{name}/actions/runs/{run_id}")
            if latest.get("status") == "completed":
                return "terminal_race"
            if latest.get("status") != "queued" or any(latest.get(key) != run.get(key) for key in identity):
                return "state_changed"
            if not read_zero_jobs():
                return "assigned_jobs"

            # A bounded DELETE is the preferred cleanup when GitHub has left an
            # exact stale zero-job queue run orphaned. If GitHub also rejects that
            # request, retain the record and authorize only a serialized replacement.
            try:
                queue.api(token, "DELETE", f"/repos/{owner}/{name}/actions/runs/{run_id}")
            except queue.QueueAPIError as delete_exc:
                if delete_exc.status not in {404, 403, 409}:
                    raise
                if delete_exc.status == 404:
                    return "deleted_verified"
                latest, _ = queue.api(token, "GET", f"/repos/{owner}/{name}/actions/runs/{run_id}")
                if latest.get("status") == "completed":
                    return "terminal_race"
                if latest.get("status") != "queued" or any(latest.get(key) != run.get(key) for key in identity):
                    return "state_changed"
                if not read_zero_jobs():
                    return "assigned_jobs"
                return "delete_conflict_replacement_candidate"

            try:
                queue.api(token, "GET", f"/repos/{owner}/{name}/actions/runs/{run_id}")
            except queue.QueueAPIError as read_exc:
                if read_exc.status == 404:
                    return "deleted_verified"
                raise
            return "delete_unverified"

    for _ in range(6):
        latest, _ = queue.api(token, "GET", f"/repos/{owner}/{name}/actions/runs/{run_id}")
        if latest.get("status") == "completed":
            return "cancelled_verified" if latest.get("conclusion") == "cancelled" else "terminal_race"
        if latest.get("status") != "queued" or any(latest.get(key) != run.get(key) for key in identity):
            return "state_changed"
        queue.time.sleep(1)
    return "force_cancel_unverified" if force_cancel else "cancel_unverified"


def _verified_zero_job_replacement_candidate(
    token: str,
    owner: str,
    name: str,
    workflow_id: int,
    run: dict[str, Any],
    now: int,
) -> bool:
    """Revalidate a sole stale queue run before dispatching one serialized replacement."""
    run_id = run.get("id")
    if (
        type(run_id) is not int
        or run_id <= 0
        or run.get("workflow_id") != workflow_id
        or run.get("path") != ".github/workflows/gateway-inbox-queue.yml"
        or run.get("event") not in {"workflow_dispatch", "schedule"}
        or run.get("head_branch") != "main"
        or run.get("status") != "queued"
    ):
        return False
    created_at = run.get("created_at")
    if not isinstance(created_at, str) or now - queue.epoch(created_at) < queue.STALE_QUEUED_RUN_AGE_SECONDS:
        return False
    jobs_payload, _ = queue.api(
        token, "GET", f"/repos/{owner}/{name}/actions/runs/{run_id}/jobs?per_page=100"
    )
    jobs = jobs_payload.get("jobs") if isinstance(jobs_payload, dict) else None
    total = jobs_payload.get("total_count") if isinstance(jobs_payload, dict) else None
    if not isinstance(jobs, list) or type(total) is not int or total != len(jobs):
        raise ValueError("replacement queue worker job inventory is incomplete")
    if jobs:
        return False
    latest, _ = queue.api(token, "GET", f"/repos/{owner}/{name}/actions/runs/{run_id}")
    identity = ("workflow_id", "path", "event", "head_branch", "created_at")
    return (
        latest.get("status") == "queued"
        and all(latest.get(key) == run.get(key) for key in identity)
        and now - queue.epoch(str(latest.get("created_at") or "")) >= queue.STALE_QUEUED_RUN_AGE_SECONDS
    )


def recover_queue_worker(token: str, owner: str, name: str, now: int) -> dict[str, Any]:
    workflow_id: int | None = None
    queued: list[dict[str, Any]] | None = None
    in_progress: list[dict[str, Any]] | None = None
    cancelled: list[int] = []
    deleted: list[int] = []
    skipped: list[dict[str, Any]] = []
    try:
        workflow, _ = queue.api(token, "GET", f"/repos/{owner}/{name}/actions/workflows/gateway-inbox-queue.yml")
        workflow_id = workflow.get("id") if isinstance(workflow, dict) else None
        if type(workflow_id) is not int or workflow_id <= 0:
            raise ValueError("the exact durable Apply workflow identity is unavailable")
        if workflow.get("path") != ".github/workflows/gateway-inbox-queue.yml":
            raise ValueError("the durable Apply workflow path does not match the protected contract")

        queued = _workflow_runs(token, owner, name, workflow_id, "queued")
        in_progress = _workflow_runs(token, owner, name, workflow_id, "in_progress")
        for run in queued:
            run_id = run.get("id")
            created_at = run.get("created_at")
            try:
                age = max(0, now - queue.epoch(str(created_at or "")))
            except Exception:
                skipped.append({"run_id": run_id, "reason": "unknown_age"})
                continue
            if age < queue.STALE_QUEUED_RUN_AGE_SECONDS:
                continue
            outcome = cancel_stale_queue_worker(token, owner, name, workflow_id, run, now)
            if outcome == "cancelled_verified":
                cancelled.append(run_id)
            elif outcome == "deleted_verified":
                deleted.append(run_id)
            elif outcome not in {"assigned_jobs", "state_changed", "recent_after_recheck", "terminal_race"}:
                skipped.append({"run_id": run_id, "reason": outcome})

        queued_after = _workflow_runs(token, owner, name, workflow_id, "queued")
        in_progress_after = _workflow_runs(token, owner, name, workflow_id, "in_progress")
        replacement_run_id = None
        replacement_candidates = {
            item.get("run_id")
            for item in skipped
            if item.get("reason") in {
                "force_cancel_conflict_replacement_candidate",
                "delete_conflict_replacement_candidate",
            }
        }
        # The queue workflow's shared concurrency group is the serialization boundary.
        # If GitHub refuses both cancel endpoints, allow one replacement only when the
        # exact stale run remains the sole queued worker, has zero jobs, and no worker
        # is in progress. A late start of the old run and the replacement cannot overlap.
        if not in_progress_after and len(queued_after) == 1:
            candidate = queued_after[0]
            if candidate.get("id") in replacement_candidates and _verified_zero_job_replacement_candidate(
                token, owner, name, workflow_id, candidate, now
            ):
                replacement_run_id = candidate["id"]
        dispatch_required = not in_progress_after and (not queued_after or replacement_run_id is not None)
        return {
            "workflow_id": workflow_id,
            "queued_before": len(queued),
            "in_progress_before": len(in_progress),
            "cancelled_run_ids": cancelled,
            "deleted_run_ids": deleted,
            "skipped": skipped,
            "queued_after": len(queued_after),
            "in_progress_after": len(in_progress_after),
            "replacement_dispatch_run_id": replacement_run_id,
            "dispatch_required": dispatch_required,
        }
    except queue.QueueAPIError as exc:
        from gateway.rate_limit import is_rate_limit_response, safe_rate_limit_headers, retry_at_iso

        if not is_rate_limit_response(exc.status, exc.headers, exc.message):
            raise
        headers = safe_rate_limit_headers(exc.headers)
        return {
            "workflow_id": workflow_id,
            "queued_before": len(queued) if queued is not None else None,
            "in_progress_before": len(in_progress) if in_progress is not None else None,
            "cancelled_run_ids": cancelled,
            "deleted_run_ids": deleted,
            "skipped": skipped,
            "queued_after": None,
            "in_progress_after": None,
            "dispatch_required": False,
            "rate_limit_deferred": True,
            "http_status": exc.status,
            "rate_limit_headers": headers,
            "retry_at": retry_at_iso(headers, now_epoch=now),
        }


def parse_exact_stale_run_ids(value: str) -> list[int]:
    """Parse at most five explicitly selected run IDs; reject duplicates and malformed values."""
    raw = [item.strip() for item in value.split(",") if item.strip()]
    if len(raw) > 5 or any(not item.isdigit() or int(item) <= 0 for item in raw):
        raise ValueError("exact stale run IDs must be one to five positive integers")
    parsed = [int(item) for item in raw]
    if len(parsed) != len(set(parsed)):
        raise ValueError("exact stale run IDs must be unique")
    return parsed


def cancel_pending_noop_batch_admission(
    token: str, owner: str, name: str, run: dict[str, Any], now: int
) -> dict[str, Any]:
    """Cancel only an exact pending no-op Batch Admission event for a Gateway Request Issue.

    The request Issue remains durable and is processed by the normal Apply queue. This
    helper never cancels a gateway-batch:v1 Issue and never deletes workflow-run records.
    """
    run_id = run.get("id")
    display_title = run.get("display_title")
    if (
        type(run_id) is not int
        or run_id <= 0
        or run.get("status") != "pending"
        or run.get("event") != "issues"
        or run.get("name") != "Gateway Batch admission"
        or run.get("path") != ".github/workflows/gateway-inbox-batch-admission.yml"
        or run.get("head_branch") != "main"
        or not isinstance(display_title, str)
        or not display_title.startswith("[Gateway Request]")
    ):
        return {"run_id": run_id, "outcome": "not_exact_noop_batch_admission"}

    created_at = run.get("created_at")
    if not isinstance(created_at, str) or now - queue.epoch(created_at) < queue.STALE_QUEUED_RUN_AGE_SECONDS:
        return {"run_id": run_id, "outcome": "recent_or_unknown_age"}

    title_query = urllib.parse.quote_plus(
        f'repo:{owner}/{name} is:issue in:title "{display_title}"'
    )
    issue_payload, _ = queue.api(token, "GET", f"/search/issues?q={title_query}&per_page=10")
    items = issue_payload.get("items") if isinstance(issue_payload, dict) else None
    if not isinstance(items, list):
        raise ValueError("pending Batch Admission source Issue search is malformed")
    exact_issues = [
        item for item in items
        if isinstance(item, dict) and item.get("title") == display_title
    ]
    if len(exact_issues) != 1:
        return {"run_id": run_id, "outcome": "source_issue_unverified"}
    source_issue = exact_issues[0]
    body = source_issue.get("body")
    if (
        isinstance(source_issue.get("pull_request"), dict)
        or not isinstance(body, str)
        or not body.startswith("gateway-request:v1")
    ):
        return {
            "run_id": run_id,
            "outcome": "source_issue_not_gateway_request",
            "source_issue_number": source_issue.get("number"),
        }

    cancel_query = urllib.parse.quote_plus(
        f'repo:{owner}/{name} is:issue "workflow.run.cancel" "{run_id}"'
    )
    cancel_payload, _ = queue.api(token, "GET", f"/search/issues?q={cancel_query}&per_page=10")
    cancel_items = cancel_payload.get("items") if isinstance(cancel_payload, dict) else None
    if not isinstance(cancel_items, list):
        raise ValueError("pending Batch Admission cancellation-request search is malformed")
    prior_cancels = [
        item for item in cancel_items
        if isinstance(item, dict) and queue.is_gateway_request_issue(item)
    ]
    if len(prior_cancels) > 1 or any(item.get("state") != "closed" for item in prior_cancels):
        return {
            "run_id": run_id,
            "outcome": "manual_review_required",
            "source_issue_number": source_issue.get("number"),
            "prior_cancel_request_numbers": [item.get("number") for item in prior_cancels],
        }

    identity = (
        "workflow_id", "path", "event", "head_branch", "created_at",
        "display_title", "head_sha", "name",
    )

    def read_zero_jobs() -> bool:
        jobs_payload, _ = queue.api(
            token, "GET", f"/repos/{owner}/{name}/actions/runs/{run_id}/jobs?per_page=100"
        )
        jobs = jobs_payload.get("jobs") if isinstance(jobs_payload, dict) else None
        total = jobs_payload.get("total_count") if isinstance(jobs_payload, dict) else None
        if not isinstance(jobs, list) or type(total) is not int or total != len(jobs):
            raise ValueError("pending Batch Admission job inventory is incomplete")
        return not jobs

    def read_unchanged_pending() -> bool:
        live, _ = queue.api(token, "GET", f"/repos/{owner}/{name}/actions/runs/{run_id}")
        return (
            live.get("status") == "pending"
            and all(live.get(key) == run.get(key) for key in identity)
            and now - queue.epoch(str(live.get("created_at") or "")) >= queue.STALE_QUEUED_RUN_AGE_SECONDS
        )

    if not read_zero_jobs():
        return {"run_id": run_id, "outcome": "assigned_jobs"}
    if not read_unchanged_pending():
        return {"run_id": run_id, "outcome": "state_changed"}

    force_cancel = False
    try:
        queue.api(token, "POST", f"/repos/{owner}/{name}/actions/runs/{run_id}/cancel")
    except queue.QueueAPIError as exc:
        if exc.status != 409:
            raise
        latest, _ = queue.api(token, "GET", f"/repos/{owner}/{name}/actions/runs/{run_id}")
        if latest.get("status") == "completed":
            return {"run_id": run_id, "outcome": "terminal_race"}
        if latest.get("status") != "pending" or any(latest.get(key) != run.get(key) for key in identity):
            return {"run_id": run_id, "outcome": "state_changed"}
        if not read_zero_jobs():
            return {"run_id": run_id, "outcome": "assigned_jobs"}
        force_cancel = True

    if force_cancel:
        try:
            queue.api(token, "POST", f"/repos/{owner}/{name}/actions/runs/{run_id}/force-cancel")
        except queue.QueueAPIError as exc:
            if exc.status != 409:
                raise
            latest, _ = queue.api(token, "GET", f"/repos/{owner}/{name}/actions/runs/{run_id}")
            if latest.get("status") == "completed":
                return {"run_id": run_id, "outcome": "terminal_race"}
            if latest.get("status") != "pending" or any(latest.get(key) != run.get(key) for key in identity):
                return {"run_id": run_id, "outcome": "state_changed"}
            if not read_zero_jobs():
                return {"run_id": run_id, "outcome": "assigned_jobs"}
            return {
                "run_id": run_id,
                "outcome": "force_cancel_conflict_manual_review",
                "source_issue_number": source_issue.get("number"),
            }

    for _ in range(8):
        latest, _ = queue.api(token, "GET", f"/repos/{owner}/{name}/actions/runs/{run_id}")
        if latest.get("status") == "completed":
            return {
                "run_id": run_id,
                "outcome": "cancelled_verified" if latest.get("conclusion") == "cancelled" else "terminal_race",
                "source_issue_number": source_issue.get("number"),
                "source_issue_state": source_issue.get("state"),
                "prior_cancel_request_numbers": [item.get("number") for item in prior_cancels],
            }
        if latest.get("status") != "pending" or any(latest.get(key) != run.get(key) for key in identity):
            return {"run_id": run_id, "outcome": "state_changed"}
        queue.time.sleep(1)
    raise ValueError("pending no-op Batch Admission cancellation was not verified")


def recover_exact_stale_run(
    token: str, owner: str, name: str, run_id: int, now: int
) -> dict[str, Any]:
    """Recover one exact stale PR run or pending no-op Batch Admission issue event.

    PR-run deletion retains its closed-PR/absent-branch/zero-job gate. Pending issue
    events are eligible only for the exact Batch Admission workflow when the unique
    source Issue is a gateway-request:v1 request; that path never deletes run records.
    """
    if type(run_id) is not int or run_id <= 0:
        raise ValueError("exact stale run ID must be a positive integer")
    base = f"/repos/{owner}/{name}/actions/runs/{run_id}"
    run, _ = queue.api(token, "GET", base)
    if not isinstance(run, dict) or run.get("id") != run_id:
        return {"run_id": run_id, "outcome": "run_identity_mismatch"}
    if run.get("status") == "pending" and run.get("event") == "issues":
        return cancel_pending_noop_batch_admission(token, owner, name, run, now)
    if run.get("status") != "queued":
        return {"run_id": run_id, "outcome": "not_queued"}
    if run.get("event") != "pull_request":
        return {"run_id": run_id, "outcome": "unsupported_source_event"}
    path = run.get("path")
    if not isinstance(path, str) or not path.startswith(".github/workflows/") or not path.endswith((".yml", ".yaml")):
        return {"run_id": run_id, "outcome": "workflow_path_unverified"}
    branch = run.get("head_branch")
    if not isinstance(branch, str) or not branch.strip():
        return {"run_id": run_id, "outcome": "head_branch_unverified"}
    created_at = run.get("created_at")
    if not isinstance(created_at, str) or now - queue.epoch(created_at) < queue.STALE_QUEUED_RUN_AGE_SECONDS:
        return {"run_id": run_id, "outcome": "recent_or_unknown_age"}

    head_query = urllib.parse.quote_plus(f"{owner}:{branch}")
    prs, _ = queue.api(
        token, "GET",
        f"/repos/{owner}/{name}/pulls?state=all&head={head_query}&per_page=20",
    )
    if not isinstance(prs, list) or not prs:
        return {"run_id": run_id, "outcome": "source_pr_unverified"}
    source_prs = [
        item for item in prs
        if isinstance(item, dict) and item.get("state") in {"open", "closed"}
    ]
    if len(source_prs) != len(prs) or any(item.get("state") != "closed" for item in source_prs):
        return {"run_id": run_id, "outcome": "source_pr_active_or_ambiguous"}

    try:
        queue.api(token, "GET", f"/repos/{owner}/{name}/branches/{urllib.parse.quote(branch, safe='')}")
        return {"run_id": run_id, "outcome": "head_branch_still_exists"}
    except queue.QueueAPIError as exc:
        if exc.status != 404:
            raise
        queue.mark_handled_http_error(exc, 404)

    jobs_payload, _ = queue.api(token, "GET", base + "/jobs?per_page=100")
    jobs = jobs_payload.get("jobs") if isinstance(jobs_payload, dict) else None
    total = jobs_payload.get("total_count") if isinstance(jobs_payload, dict) else None
    if not isinstance(jobs, list) or type(total) is not int or total != len(jobs):
        raise ValueError("exact stale run job inventory is incomplete")
    if jobs:
        return {"run_id": run_id, "outcome": "assigned_jobs"}

    outcome = queue.cancel_verified_stale_queued_run(
        token, owner, name, run, now, allow_delete=True
    )
    return {
        "run_id": run_id,
        "outcome": outcome,
        "source_pr_numbers": [item.get("number") for item in source_prs],
        "head_branch_absent": True,
    }


MAX_PENDING_NOOP_BATCH_ADMISSION_RECOVERIES = 5
QUEUE_DRAIN_DUPLICATE_MIN_AGE_SECONDS = 120
MAX_PENDING_QUEUE_DRAIN_CANCELLATIONS = 10
MAX_PENDING_QUEUE_DRAIN_ATTEMPTS = 20
MAX_PENDING_NOOP_BATCH_ADMISSION_ATTEMPTS = 10


def cancel_pending_queue_drain_run(
    token: str, owner: str, name: str, run: dict[str, Any], now: int
) -> dict[str, Any]:
    """Cancel one exact, duplicate pending queue-drain scan; never delete its record."""
    run_id = run.get("id")
    prefix = "Gateway Issue Inbox Apply queue / queue-drain-"
    if (
        type(run_id) is not int
        or run_id <= 0
        or run.get("status") != "pending"
        or run.get("event") != "workflow_dispatch"
        or run.get("path") != ".github/workflows/gateway-inbox-queue.yml"
        or run.get("head_branch") != "main"
        or not isinstance(run.get("name"), str)
        or not run["name"].startswith(prefix)
        or not isinstance(run.get("display_title"), str)
        or not run["display_title"].startswith(prefix)
    ):
        return {"run_id": run_id, "outcome": "not_exact_queue_drain"}
    created_at = run.get("created_at")
    if (
        not isinstance(created_at, str)
        or now - queue.epoch(created_at) < QUEUE_DRAIN_DUPLICATE_MIN_AGE_SECONDS
    ):
        return {"run_id": run_id, "outcome": "recent_or_unknown_age"}

    identity = (
        "workflow_id", "path", "event", "head_branch", "created_at",
        "display_title", "head_sha", "name",
    )

    def read_zero_jobs() -> bool:
        jobs_payload, _ = queue.api(
            token, "GET", f"/repos/{owner}/{name}/actions/runs/{run_id}/jobs?per_page=100"
        )
        jobs = jobs_payload.get("jobs") if isinstance(jobs_payload, dict) else None
        total = jobs_payload.get("total_count") if isinstance(jobs_payload, dict) else None
        if not isinstance(jobs, list) or type(total) is not int or total != len(jobs):
            raise ValueError("pending queue-drain job inventory is incomplete")
        return not jobs

    def read_unchanged_pending() -> bool:
        live, _ = queue.api(token, "GET", f"/repos/{owner}/{name}/actions/runs/{run_id}")
        live_created = live.get("created_at")
        return (
            live.get("status") == "pending"
            and all(live.get(key) == run.get(key) for key in identity)
            and isinstance(live_created, str)
            and now - queue.epoch(live_created) >= QUEUE_DRAIN_DUPLICATE_MIN_AGE_SECONDS
        )

    if not read_zero_jobs():
        return {"run_id": run_id, "outcome": "assigned_jobs"}
    if not read_unchanged_pending():
        return {"run_id": run_id, "outcome": "state_changed"}

    force_cancel = False
    try:
        queue.api(token, "POST", f"/repos/{owner}/{name}/actions/runs/{run_id}/cancel")
    except queue.QueueAPIError as exc:
        if exc.status != 409:
            raise
        latest, _ = queue.api(token, "GET", f"/repos/{owner}/{name}/actions/runs/{run_id}")
        if latest.get("status") == "completed":
            return {"run_id": run_id, "outcome": "terminal_race"}
        if latest.get("status") != "pending" or any(latest.get(key) != run.get(key) for key in identity):
            return {"run_id": run_id, "outcome": "state_changed"}
        if not read_zero_jobs():
            return {"run_id": run_id, "outcome": "assigned_jobs"}
        force_cancel = True

    if force_cancel:
        try:
            queue.api(token, "POST", f"/repos/{owner}/{name}/actions/runs/{run_id}/force-cancel")
        except queue.QueueAPIError as exc:
            if exc.status != 409:
                raise
            latest, _ = queue.api(token, "GET", f"/repos/{owner}/{name}/actions/runs/{run_id}")
            if latest.get("status") == "completed":
                return {"run_id": run_id, "outcome": "terminal_race"}
            if latest.get("status") != "pending" or any(latest.get(key) != run.get(key) for key in identity):
                return {"run_id": run_id, "outcome": "state_changed"}
            if not read_zero_jobs():
                return {"run_id": run_id, "outcome": "assigned_jobs"}
            return {"run_id": run_id, "outcome": "force_cancel_conflict_manual_review"}

    for _ in range(8):
        latest, _ = queue.api(token, "GET", f"/repos/{owner}/{name}/actions/runs/{run_id}")
        if latest.get("status") == "completed":
            return {
                "run_id": run_id,
                "outcome": "cancelled_verified" if latest.get("conclusion") == "cancelled" else "terminal_race",
            }
        if latest.get("status") != "pending" or any(latest.get(key) != run.get(key) for key in identity):
            return {"run_id": run_id, "outcome": "state_changed"}
        queue.time.sleep(1)
    raise ValueError("pending queue-drain cancellation was not verified")


def repository_pending_queue_drain_inventory(
    token: str, owner: str, name: str, now: int
) -> dict[str, Any]:
    """Keep the newest pending generic queue scan and cancel only older duplicate scans."""
    try:
        payload, headers = queue.api_with_workflow_job_token(
            token,
            "GET",
            f"/repos/{owner}/{name}/actions/runs?status=pending&per_page=100",
        )
        runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
        total_count = payload.get("total_count") if isinstance(payload, dict) else None
        if not isinstance(runs, list):
            raise ValueError("pending queue workflow-run inventory is malformed")
        prefix = "Gateway Issue Inbox Apply queue / queue-drain-"
        candidates = [
            run for run in runs
            if isinstance(run, dict)
            and run.get("status") == "pending"
            and run.get("event") == "workflow_dispatch"
            and run.get("path") == ".github/workflows/gateway-inbox-queue.yml"
            and run.get("head_branch") == "main"
            and isinstance(run.get("name"), str)
            and run["name"].startswith(prefix)
            and isinstance(run.get("display_title"), str)
            and run["display_title"].startswith(prefix)
            and isinstance(run.get("created_at"), str)
        ]
        candidates.sort(
            key=lambda item: (item.get("created_at", ""), item.get("id", 0)),
            reverse=True,
        )
        keeper_run_id = candidates[0].get("id") if candidates else None
        eligible = [
            run for run in candidates[1:]
            if now - queue.epoch(run["created_at"]) >= QUEUE_DRAIN_DUPLICATE_MIN_AGE_SECONDS
        ]
        outcomes = []
        cancelled = []
        for run in eligible[:MAX_PENDING_QUEUE_DRAIN_ATTEMPTS]:
            outcome = cancel_pending_queue_drain_run(token, owner, name, run, now)
            outcomes.append(outcome)
            if outcome.get("outcome") == "cancelled_verified" and type(outcome.get("run_id")) is int:
                cancelled.append(outcome["run_id"])
            if len(cancelled) >= MAX_PENDING_QUEUE_DRAIN_CANCELLATIONS:
                break
        sample_limited = (
            (type(total_count) is int and total_count > len(runs))
            or "rel=\"next\"" in str((headers or {}).get("Link", ""))
            or len(eligible) > len(outcomes)
        )
        return {
            "available": True,
            "pending_total_count": total_count if type(total_count) is int else None,
            "candidate_count": len(candidates),
            "eligible_duplicate_count": len(eligible),
            "keeper_run_id": keeper_run_id,
            "attempted_count": len(outcomes),
            "cancelled_run_ids": cancelled,
            "outcomes": outcomes,
            "sample_limited": sample_limited,
        }
    except queue.QueueAPIError as exc:
        return {
            "available": False,
            "error_type": "QueueAPIError",
            "http_status": exc.status,
            "cancelled_run_ids": [],
            "outcomes": [],
            "sample_limited": True,
        }
    except (ValueError, TypeError, KeyError) as exc:
        return {
            "available": False,
            "error_type": type(exc).__name__,
            "cancelled_run_ids": [],
            "outcomes": [],
            "sample_limited": True,
        }


def repository_pending_noop_batch_admission_inventory(
    token: str, owner: str, name: str, now: int
) -> dict[str, Any]:
    """Cancel a bounded number of exact pending Batch Admission no-op events."""
    try:
        payload, headers = queue.api_with_workflow_job_token(
            token,
            "GET",
            f"/repos/{owner}/{name}/actions/runs?status=pending&per_page=100",
        )
        runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
        total_count = payload.get("total_count") if isinstance(payload, dict) else None
        if not isinstance(runs, list):
            raise ValueError("pending workflow-run inventory is malformed")
        sample_limited = (
            (type(total_count) is int and total_count > len(runs))
            or "rel=\"next\"" in str((headers or {}).get("Link", ""))
        )
        candidates = [
            run for run in runs
            if isinstance(run, dict)
            and run.get("status") == "pending"
            and run.get("event") == "issues"
            and run.get("name") == "Gateway Batch admission"
            and run.get("path") == ".github/workflows/gateway-inbox-batch-admission.yml"
            and run.get("head_branch") == "main"
            and isinstance(run.get("display_title"), str)
            and run["display_title"].startswith("[Gateway Request]")
            and isinstance(run.get("created_at"), str)
            and now - queue.epoch(run["created_at"]) >= queue.STALE_QUEUED_RUN_AGE_SECONDS
        ]
        candidates.sort(key=lambda item: (item.get("created_at", ""), item.get("id", 0)))
        outcomes = []
        cancelled = []
        for run in candidates[:MAX_PENDING_NOOP_BATCH_ADMISSION_ATTEMPTS]:
            outcome = cancel_pending_noop_batch_admission(token, owner, name, run, now)
            outcomes.append(outcome)
            if outcome.get("outcome") == "cancelled_verified" and type(outcome.get("run_id")) is int:
                cancelled.append(outcome["run_id"])
            if len(cancelled) >= MAX_PENDING_NOOP_BATCH_ADMISSION_RECOVERIES:
                break
        return {
            "available": True,
            "pending_total_count": total_count if type(total_count) is int else None,
            "candidate_count": len(candidates),
            "attempted_count": len(outcomes),
            "cancelled_run_ids": cancelled,
            "outcomes": outcomes,
            "sample_limited": sample_limited or len(candidates) > len(outcomes),
        }
    except queue.QueueAPIError as exc:
        return {
            "available": False,
            "error_type": "QueueAPIError",
            "http_status": exc.status,
            "cancelled_run_ids": [],
            "outcomes": [],
            "sample_limited": True,
        }
    except (ValueError, TypeError, KeyError) as exc:
        return {
            "available": False,
            "error_type": type(exc).__name__,
            "cancelled_run_ids": [],
            "outcomes": [],
            "sample_limited": True,
        }


def reconcile_recovery(
    token: str, owner: str, name: str, now: int, exact_run_ids: list[int] | None = None
) -> dict[str, Any]:
    """Reconcile stale runs, duplicate queue scans, no-op admissions, and the queue worker."""
    repository_inventory = queue.repository_queued_run_inventory(
        token, owner, name, now, cancel_stale=True
    )
    pending_queue_drain = repository_pending_queue_drain_inventory(
        token, owner, name, now
    )
    pending_noop_batch_admission = repository_pending_noop_batch_admission_inventory(
        token, owner, name, now
    )
    exact_run_recovery = [
        recover_exact_stale_run(token, owner, name, run_id, now)
        for run_id in (exact_run_ids or [])
    ]
    queue_worker = recover_queue_worker(token, owner, name, now)
    return {
        "repository_stale_inventory": repository_inventory,
        "pending_queue_drain_recovery": pending_queue_drain,
        "pending_noop_batch_admission_recovery": pending_noop_batch_admission,
        "exact_run_recovery": exact_run_recovery,
        "repository_inventory_deferred": (
            repository_inventory.get("available") is not True
            or repository_inventory.get("sample_limited") is True
        ),
        "pending_queue_drain_deferred": (
            pending_queue_drain.get("available") is not True
            or pending_queue_drain.get("sample_limited") is True
        ),
        "pending_noop_batch_admission_deferred": (
            pending_noop_batch_admission.get("available") is not True
            or pending_noop_batch_admission.get("sample_limited") is True
        ),
        "queue_worker_recovery": queue_worker,
    }


def main() -> int:
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if not token or repository.count("/") != 1:
        raise SystemExit("Gateway queue recovery requires the repository-scoped Actions token")
    owner, name = repository.split("/", 1)
    now = int(time.time())

    usage = ApiUsageCollector("gateway.queue.wake_recovery", "GATEWAY-QUEUE-RECOVERY")
    exact_run_ids = parse_exact_stale_run_ids(os.environ.get("GATEWAY_EXACT_STALE_RUN_IDS", ""))
    try:
        with capture_api_usage(usage):
            if exact_run_ids:
                summary = reconcile_recovery(token, owner, name, now, exact_run_ids=exact_run_ids)
            else:
                summary = reconcile_recovery(token, owner, name, now)
    finally:
        usage_path = os.environ.get("GATEWAY_API_USAGE_FILE", "")
        if usage_path:
            write_usage_artifact(usage, usage_path)
    repository_inventory = summary["repository_stale_inventory"]
    pending_queue_drain = summary.get("pending_queue_drain_recovery", {})
    pending_noop_batch_admission = summary.get("pending_noop_batch_admission_recovery", {})
    queue_worker = summary["queue_worker_recovery"]
    exact_run_recovery = summary.get("exact_run_recovery", [])
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as output:
            deferred = queue_worker.get("rate_limit_deferred") is True
            output.write(f"dispatch_required={'true' if queue_worker['dispatch_required'] else 'false'}\n")
            output.write(f"repository_inventory_available={'true' if repository_inventory.get('available') is True else 'false'}\n")
            output.write(f"repository_inventory_deferred={'true' if summary['repository_inventory_deferred'] else 'false'}\n")
            output.write("cancelled_run_ids=" + ",".join(
                str(item) for item in repository_inventory.get("cancelled_run_ids", [])
                + pending_queue_drain.get("cancelled_run_ids", [])
                + pending_noop_batch_admission.get("cancelled_run_ids", [])
                + queue_worker["cancelled_run_ids"]
            ) + "\n")
            output.write("pending_queue_drain_cancelled_ids=" + ",".join(
                str(item) for item in pending_queue_drain.get("cancelled_run_ids", [])
            ) + "\n")
            output.write("pending_queue_drain_deferred=" + (
                "true" if summary.get("pending_queue_drain_deferred") else "false"
            ) + "\n")
            output.write("pending_noop_batch_admission_cancelled_ids=" + ",".join(
                str(item) for item in pending_noop_batch_admission.get("cancelled_run_ids", [])
            ) + "\n")
            output.write("pending_noop_batch_admission_deferred=" + (
                "true" if summary.get("pending_noop_batch_admission_deferred") else "false"
            ) + "\n")
            output.write("deleted_run_ids=" + ",".join(
                str(item) for item in repository_inventory.get("deleted_run_ids", [])
                + queue_worker.get("deleted_run_ids", [])
            ) + "\n")
            output.write("exact_run_outcomes=" + json.dumps(
                exact_run_recovery, sort_keys=True, separators=(",", ":")
            ) + "\n")
            queued_after = queue_worker.get("queued_after")
            in_progress_after = queue_worker.get("in_progress_after")
            output.write(f"queued_remaining={queued_after if type(queued_after) is int else 'unknown'}\n")
            output.write(f"in_progress_remaining={in_progress_after if type(in_progress_after) is int else 'unknown'}\n")
            output.write(f"rate_limit_deferred={'true' if deferred else 'false'}\n")
            if deferred:
                output.write(f"rate_limit_http_status={queue_worker['http_status']}\n")
                output.write(f"rate_limit_retry_at={queue_worker['retry_at']}\n")
                output.write("rate_limit_headers_json=" + json.dumps(
                    queue_worker["rate_limit_headers"], sort_keys=True, separators=(",", ":")
                ) + "\n")
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as summary_file:
            summary_file.write("### Stale Actions run reconciliation\n\n")
            summary_file.write(f"- Repository-wide inventory available: {repository_inventory.get('available') is True}\n")
            summary_file.write(f"- Repository-wide cleanup deferred: {summary['repository_inventory_deferred']}\n")
            if repository_inventory.get("error_type"):
                summary_file.write(f"- Repository-wide inventory error type: {repository_inventory['error_type']}\n")
            summary_file.write(f"- Repository-wide stale runs cancelled and verified: {len(repository_inventory.get('cancelled_run_ids', []))}\n")
            queue_drain_cancelled_count = len(pending_queue_drain.get("cancelled_run_ids", []))
            queue_drain_deferred = summary.get("pending_queue_drain_deferred")
            summary_file.write(
                f"- Duplicate pending queue-drain scans cancelled and verified: {queue_drain_cancelled_count}\n"
            )
            summary_file.write(
                f"- Pending queue-drain coalescing deferred: {queue_drain_deferred}\n"
            )
            pending_cancelled_count = len(pending_noop_batch_admission.get("cancelled_run_ids", []))
            pending_recovery_deferred = summary.get("pending_noop_batch_admission_deferred")
            summary_file.write(
                f"- Pending no-op Batch Admission runs cancelled and verified: {pending_cancelled_count}\n"
            )
            summary_file.write(
                f"- Pending no-op Batch Admission recovery deferred: {pending_recovery_deferred}\n"
            )
            summary_file.write(f"- Durable queue runs cancelled and verified: {len(queue_worker['cancelled_run_ids'])}\n")
            summary_file.write(f"- Repository-wide orphaned runs deleted and verified: {len(repository_inventory.get('deleted_run_ids', []))}\n")
            summary_file.write(f"- Durable queue runs deleted and verified: {len(queue_worker.get('deleted_run_ids', []))}\n")
            summary_file.write(f"- Explicit exact-run recoveries: {json.dumps(exact_run_recovery, sort_keys=True)}\n")
            if queue_worker.get("rate_limit_deferred") is True:
                summary_file.write("### Queue wake deferred by explicit GitHub rate limit\n\n")
                summary_file.write(f"- HTTP status: {queue_worker['http_status']}\n")
                summary_file.write(f"- Retry at (UTC): {queue_worker['retry_at']}\n")
                summary_file.write(f"- Available response headers: `{json.dumps(queue_worker['rate_limit_headers'], sort_keys=True)}`\n")
                summary_file.write("- Durable queue admission remains queued; no replacement scan was dispatched.\n")
                summary_file.write("- The scheduled queue worker remains the bounded recovery path.\n")
            else:
                summary_file.write(f"- Queue runs still queued: {queue_worker['queued_after']}\n")
                summary_file.write(f"- Queue runs in progress: {queue_worker['in_progress_after']}\n")
                summary_file.write(f"- One replacement queue scan required: {queue_worker['dispatch_required']}\n")
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
