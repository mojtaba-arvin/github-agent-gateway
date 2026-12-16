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

        next_path = queue.next_page_path(
            headers.get("link", ""), repository, "0"
        )
        if not next_path and len(result) < expected_total:
            # GitHub can omit Link even when total_count proves another page exists.
            # Synthesize only the next page of this exact workflow endpoint/query.
            if not runs:
                raise ValueError("durable Apply workflow run inventory made no progress")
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
        if not next_path:
            if len(result) != expected_total:
                raise ValueError("durable Apply workflow run inventory is incomplete")
            return result
        if not next_path.startswith(expected_prefix):
            raise ValueError("durable Apply workflow pagination escaped the exact workflow")
        if len(result) >= expected_total:
            raise ValueError("durable Apply workflow pagination continued beyond its reported total")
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
            # Workflow status can change between GitHub's total_count and page
            # responses. Restart the exact same endpoint/query once; never
            # advance past an empty page or infer that the missing run is safe.
            time.sleep(0.25)
    raise AssertionError("unreachable workflow inventory retry state")


def recover_queue_worker(token: str, owner: str, name: str, now: int) -> dict[str, Any]:
    workflow, _ = queue.api(token, "GET", f"/repos/{owner}/{name}/actions/workflows/gateway-inbox-queue.yml")
    workflow_id = workflow.get("id") if isinstance(workflow, dict) else None
    if type(workflow_id) is not int or workflow_id <= 0:
        raise ValueError("the exact durable Apply workflow identity is unavailable")
    if workflow.get("path") != ".github/workflows/gateway-inbox-queue.yml":
        raise ValueError("the durable Apply workflow path does not match the protected contract")

    queued = _workflow_runs(token, owner, name, workflow_id, "queued")
    in_progress = _workflow_runs(token, owner, name, workflow_id, "in_progress")
    cancelled: list[int] = []
    skipped: list[dict[str, Any]] = []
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
        outcome = queue.cancel_verified_stale_queued_run(token, owner, name, run, now)
        if outcome == "cancelled_verified":
            cancelled.append(run_id)
        elif outcome not in {"assigned_jobs", "state_changed", "recent_after_recheck", "terminal_race"}:
            skipped.append({"run_id": run_id, "reason": outcome})

    queued_after = _workflow_runs(token, owner, name, workflow_id, "queued")
    in_progress_after = _workflow_runs(token, owner, name, workflow_id, "in_progress")
    return {
        "workflow_id": workflow_id,
        "queued_before": len(queued),
        "in_progress_before": len(in_progress),
        "cancelled_run_ids": cancelled,
        "skipped": skipped,
        "queued_after": len(queued_after),
        "in_progress_after": len(in_progress_after),
        "dispatch_required": not queued_after and not in_progress_after,
    }


def reconcile_recovery(token: str, owner: str, name: str, now: int) -> dict[str, Any]:
    """Treat broad repository inventory as best-effort; exact queue-worker state gates wake-up."""
    repository_inventory = queue.repository_queued_run_inventory(
        token, owner, name, now, cancel_stale=True
    )
    queue_worker = recover_queue_worker(token, owner, name, now)
    return {
        "repository_stale_inventory": repository_inventory,
        "repository_inventory_deferred": (
            repository_inventory.get("available") is not True
            or repository_inventory.get("sample_limited") is True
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

    summary = reconcile_recovery(token, owner, name, now)
    repository_inventory = summary["repository_stale_inventory"]
    queue_worker = summary["queue_worker_recovery"]
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as output:
            output.write(f"dispatch_required={'true' if queue_worker['dispatch_required'] else 'false'}\n")
            output.write(f"repository_inventory_available={'true' if repository_inventory.get('available') is True else 'false'}\n")
            output.write(f"repository_inventory_deferred={'true' if summary['repository_inventory_deferred'] else 'false'}\n")
            output.write("cancelled_run_ids=" + ",".join(
                str(item) for item in repository_inventory.get("cancelled_run_ids", [])
                + queue_worker["cancelled_run_ids"]
            ) + "\n")
            output.write(f"queued_remaining={queue_worker['queued_after']}\n")
            output.write(f"in_progress_remaining={queue_worker['in_progress_after']}\n")
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as summary_file:
            summary_file.write("### Stale Actions run reconciliation\n\n")
            summary_file.write(f"- Repository-wide inventory available: {repository_inventory.get('available') is True}\n")
            summary_file.write(f"- Repository-wide cleanup deferred: {summary['repository_inventory_deferred']}\n")
            if repository_inventory.get("error_type"):
                summary_file.write(f"- Repository-wide inventory error type: {repository_inventory['error_type']}\n")
            summary_file.write(f"- Repository-wide stale runs cancelled and verified: {len(repository_inventory.get('cancelled_run_ids', []))}\n")
            summary_file.write(f"- Durable queue runs cancelled and verified: {len(queue_worker['cancelled_run_ids'])}\n")
            summary_file.write(f"- Queue runs still queued: {queue_worker['queued_after']}\n")
            summary_file.write(f"- Queue runs in progress: {queue_worker['in_progress_after']}\n")
            summary_file.write(f"- One replacement queue scan required: {queue_worker['dispatch_required']}\n")
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
