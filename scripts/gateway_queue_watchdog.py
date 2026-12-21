"""GitHub-native watchdog for missed Gateway Apply queue schedule deliveries."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway.api_cli import write_usage_artifact
from gateway.api_usage import ApiUsageCollector, capture_api_usage
from scripts import process_gateway_queue as queue

QUEUE_WORKFLOW = "gateway-inbox-queue.yml"
QUEUE_STALE_AFTER_SECONDS = 420
MAX_QUEUE_RUNS = 100
QUEUE_RUN_PAGE_SIZE = 20
MAX_QUEUE_RUN_PAGES = MAX_QUEUE_RUNS // QUEUE_RUN_PAGE_SIZE
ACTIVE_STATUSES = {"queued", "pending", "in_progress", "waiting", "requested"}


def queue_wake_decision(
    workflow_runs: list[dict[str, Any]], now: int, *, force: bool = False
) -> dict[str, Any]:
    """Wake only when no queue run is active and the last run is stale."""
    if not isinstance(workflow_runs, list):
        raise ValueError("queue workflow run inventory must be a list")
    valid_runs = [
        item for item in workflow_runs
        if isinstance(item, dict) and type(item.get("id")) is int
        and isinstance(item.get("created_at"), str)
        and isinstance(item.get("status"), str)
    ]
    active_runs = [item for item in valid_runs if item["status"] in ACTIVE_STATUSES]
    latest = max(valid_runs, key=lambda item: queue.epoch(item["created_at"])) if valid_runs else None
    age = max(0, now - queue.epoch(latest["created_at"])) if latest else None
    result = {
        "dispatch": False,
        "reason": "active_queue_run" if active_runs else "recent_queue_run",
        "active_run_ids": [item["id"] for item in active_runs],
        "latest_run_id": latest["id"] if latest else None,
        "latest_run_age_seconds": age,
    }
    if active_runs:
        return result
    if force:
        result.update({"dispatch": True, "reason": "forced_manual_wake"})
        return result
    if latest is None:
        result.update({"dispatch": True, "reason": "no_queue_run_seen"})
    elif age is not None and age >= QUEUE_STALE_AFTER_SECONDS:
        result.update({"dispatch": True, "reason": "queue_schedule_gap"})
    return result


def write_outputs(decision: dict[str, Any]) -> None:
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as output:
            output.write("dispatch=" + str(decision["dispatch"]).lower() + "\n")
            output.write("reason=" + decision["reason"] + "\n")
            output.write("latest_run_id=" + str(decision.get("latest_run_id") or "") + "\n")
            output.write("latest_run_age_seconds=" + str(decision.get("latest_run_age_seconds") or "") + "\n")
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as summary:
            summary.write("## Gateway queue watchdog\n")
            summary.write(f"- Decision: {decision['reason']}\n")
            summary.write(f"- Active queue runs: {len(decision['active_run_ids'])}\n")
            summary.write(f"- Latest queue run: {decision.get('latest_run_id') or 'none'}\n")
            summary.write(f"- Latest queue run age (seconds): {decision.get('latest_run_age_seconds') if decision.get('latest_run_age_seconds') is not None else 'unknown'}\n")
            summary.write(f"- Dispatch accepted: {bool(decision.get('dispatched'))}\n")



def recent_queue_runs(token: str, owner: str, name: str) -> list[dict[str, Any]]:
    """Read at most 100 recent queue runs in bounded pages below the API response limit."""
    result: list[dict[str, Any]] = []
    for page in range(1, MAX_QUEUE_RUN_PAGES + 1):
        payload, _ = queue.api(
            token, "GET",
            f"/repos/{owner}/{name}/actions/workflows/{QUEUE_WORKFLOW}/runs"
            f"?per_page={QUEUE_RUN_PAGE_SIZE}&page={page}",
        )
        runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
        if not isinstance(runs, list) or len(runs) > QUEUE_RUN_PAGE_SIZE:
            raise ValueError("queue workflow run inventory is incomplete")
        for item in runs:
            if (
                not isinstance(item, dict)
                or type(item.get("id")) is not int
                or not isinstance(item.get("status"), str)
                or not isinstance(item.get("created_at"), str)
            ):
                raise ValueError("queue workflow run inventory contains an invalid run")
            result.append({
                "id": item["id"],
                "status": item["status"],
                "created_at": item["created_at"],
            })
        if len(runs) < QUEUE_RUN_PAGE_SIZE:
            break
    return result[:MAX_QUEUE_RUNS]


def main() -> int:
    token = os.environ.get("GH_TOKEN", "")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if not token or repository.count("/") != 1:
        raise RuntimeError("GH_TOKEN and a valid GITHUB_REPOSITORY are required")
    owner, name = repository.split("/", 1)
    usage = ApiUsageCollector("gateway.queue.watchdog", "GATEWAY-QUEUE-WATCHDOG")
    force = os.environ.get("GATEWAY_QUEUE_WATCHDOG_FORCE", "").lower() == "true"
    decision: dict[str, Any]
    try:
        with capture_api_usage(usage):
            runs = recent_queue_runs(token, owner, name)
            decision = queue_wake_decision(runs, int(time.time()), force=force)
            if decision["dispatch"]:
                request_id = "queue-watchdog-" + str(os.environ.get("GITHUB_RUN_ID", "manual"))
                queue.api(
                    token, "POST",
                    f"/repos/{owner}/{name}/actions/workflows/{QUEUE_WORKFLOW}/dispatches",
                    {"ref": "main", "inputs": {"gateway_request_id": request_id}},
                )
                decision["dispatched"] = True
            else:
                decision["dispatched"] = False
    finally:
        write_usage_artifact(usage, os.environ.get("GATEWAY_API_USAGE_FILE"))
    write_outputs(decision)
    print(json.dumps(decision, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
