"""Privacy-safe, exact-run stage timing for Gateway Batch finalization."""
from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any


class BatchTimingError(ValueError):
    """Stage timing evidence is missing, mismatched, or out of order."""


ADMISSION_WORKFLOW_PATH = ".github/workflows/gateway-inbox-batch-admission.yml"
APPLY_WORKFLOW_PATH = ".github/workflows/gateway-inbox-batch-apply.yml"


def _timestamp(value: Any, label: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise BatchTimingError(f"{label} is missing")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise BatchTimingError(f"{label} is invalid") from exc
    if parsed.tzinfo is None:
        raise BatchTimingError(f"{label} has no timezone")
    return parsed.astimezone(timezone.utc)


def _elapsed_ms(start: Any, end: Any, label: str) -> int:
    elapsed = int((_timestamp(end, label + ".end") - _timestamp(start, label + ".start")).total_seconds() * 1000)
    if elapsed < 0:
        raise BatchTimingError(f"{label} is out of order")
    return elapsed


def incomplete_stage_timing(reason: str) -> dict[str, Any]:
    """Return an explicit incomplete marker; missing timings are never replaced with zero."""
    safe_reason = reason if re.fullmatch(r"[A-Z0-9_]{3,80}", str(reason)) else "STAGE_TIMING_UNAVAILABLE"
    return {
        "schema_version": 1,
        "complete": False,
        "reasons": [safe_reason],
        "admission": None,
        "apply": None,
        "worker_shards": [],
        "finalizer": None,
        "admission_to_terminal_readback_ms": None,
        "admission_to_first_worker_start_ms": None,
        "worker_start_skew_ms": None,
    }


def _validate_run(
    run: Any,
    *,
    run_id: int,
    run_attempt: int,
    expected_path: str,
    label: str,
) -> tuple[datetime, datetime]:
    if not isinstance(run, dict):
        raise BatchTimingError(f"{label} run metadata is unavailable")
    if type(run.get("id")) is not int or run["id"] != run_id:
        raise BatchTimingError(f"{label} run ID mismatch")
    if type(run.get("run_attempt")) is not int or run["run_attempt"] != run_attempt:
        raise BatchTimingError(f"{label} run attempt mismatch")
    if run.get("path") != expected_path:
        raise BatchTimingError(f"{label} workflow path mismatch")
    created = _timestamp(run.get("created_at"), f"{label}.created_at")
    started = _timestamp(run.get("run_started_at"), f"{label}.run_started_at")
    if started < created:
        raise BatchTimingError(f"{label} workflow start precedes creation")
    return created, started


def _one_job(jobs: Any, name: str) -> dict[str, Any]:
    if not isinstance(jobs, list):
        raise BatchTimingError("workflow job inventory is unavailable")
    matches = [job for job in jobs if isinstance(job, dict) and job.get("name") == name]
    if len(matches) != 1:
        raise BatchTimingError("expected workflow job is missing or duplicated")
    return matches[0]


def _job_times(job: dict[str, Any], label: str, *, require_completion: bool = True) -> tuple[datetime, datetime | None]:
    started = _timestamp(job.get("started_at"), f"{label}.started_at")
    completed_value = job.get("completed_at")
    if completed_value is None and not require_completion:
        return started, None
    completed = _timestamp(completed_value, f"{label}.completed_at")
    if completed < started:
        raise BatchTimingError(f"{label} completion precedes start")
    return started, completed


def build_stage_timing(
    *,
    state: dict[str, Any],
    admission_run: dict[str, Any],
    admission_jobs: list[dict[str, Any]],
    apply_run: dict[str, Any],
    apply_jobs: list[dict[str, Any]],
    finalizer_run: dict[str, Any],
    finalizer_jobs: list[dict[str, Any]],
    expected_worker_count: int,
    terminal_state_readback_at: str,
) -> dict[str, Any]:
    """Build stage timing only from exact run/attempt and job metadata."""
    if type(expected_worker_count) is not int or not 1 <= expected_worker_count <= 5:
        raise BatchTimingError("expected worker count is invalid")

    admission_run_id = state.get("admission_run_id")
    admission_attempt = state.get("admission_run_attempt")
    admission_ref = state.get("admission_workflow_ref")
    if type(admission_run_id) is not int or admission_run_id <= 0:
        raise BatchTimingError("admission run identity is unavailable")
    if type(admission_attempt) is not int or admission_attempt <= 0:
        raise BatchTimingError("admission run attempt is unavailable")
    if not isinstance(admission_ref, str) or ADMISSION_WORKFLOW_PATH not in admission_ref or not admission_ref.endswith("@refs/heads/main"):
        raise BatchTimingError("admission workflow ref is invalid")

    apply_run_id_text = state.get("dispatch_run_id")
    apply_attempt = state.get("dispatch_run_attempt")
    if not isinstance(apply_run_id_text, str) or not apply_run_id_text.isdigit():
        raise BatchTimingError("Apply run identity is unavailable")
    apply_run_id = int(apply_run_id_text)
    if type(apply_attempt) is not int or apply_attempt <= 0:
        raise BatchTimingError("Apply run attempt is unavailable")

    admission_created, admission_started = _validate_run(
        admission_run, run_id=admission_run_id, run_attempt=admission_attempt,
        expected_path=ADMISSION_WORKFLOW_PATH, label="admission",
    )
    if admission_run.get("head_branch") != "main" or admission_run.get("head_sha") != state.get("gateway_sha"):
        raise BatchTimingError("admission workflow source identity mismatch")
    apply_created, apply_started = _validate_run(
        apply_run, run_id=apply_run_id, run_attempt=apply_attempt,
        expected_path=APPLY_WORKFLOW_PATH, label="Apply",
    )
    if apply_run.get("head_branch") != "main":
        raise BatchTimingError("Apply workflow source branch mismatch")
    finalizer_run_id = finalizer_run.get("id") if isinstance(finalizer_run, dict) else None
    finalizer_attempt = finalizer_run.get("run_attempt") if isinstance(finalizer_run, dict) else None
    if type(finalizer_run_id) is not int or type(finalizer_attempt) is not int:
        raise BatchTimingError("finalizer run identity is unavailable")
    finalizer_created, finalizer_run_started = _validate_run(
        finalizer_run, run_id=finalizer_run_id, run_attempt=finalizer_attempt,
        expected_path=APPLY_WORKFLOW_PATH, label="finalizer",
    )
    if finalizer_run.get("head_branch") != "main":
        raise BatchTimingError("finalizer workflow source branch mismatch")

    admission_job = _one_job(admission_jobs, "admit")
    admission_job_started, admission_job_completed = _job_times(admission_job, "admission_job")
    prepare_job = _one_job(apply_jobs, "Correlate exact run and lease target matrix")
    prepare_started, prepare_completed = _job_times(prepare_job, "prepare_job")
    finalizer_job = _one_job(finalizer_jobs, "Reconcile artifacts and freeze batch outcome")
    finalizer_started, finalizer_completed = _job_times(finalizer_job, "finalizer_job", require_completion=False)

    shard_jobs: dict[int, dict[str, Any]] = {}
    for job in apply_jobs:
        if not isinstance(job, dict) or not isinstance(job.get("name"), str):
            continue
        match = re.fullmatch(r"Read target shard ([1-5])", job["name"])
        if match:
            index = int(match.group(1))
            if index in shard_jobs:
                raise BatchTimingError("worker shard job is duplicated")
            shard_jobs[index] = job
    if set(shard_jobs) != set(range(1, expected_worker_count + 1)):
        raise BatchTimingError("worker shard job inventory is incomplete")

    admitted_at = _timestamp(state.get("admitted_at"), "admitted_at")
    terminal_readback = _timestamp(terminal_state_readback_at, "terminal_state_readback_at")
    admission_to_terminal = _elapsed_ms(state.get("admitted_at"), terminal_state_readback_at, "admission_to_terminal_readback")
    admission_to_job_start = _elapsed_ms(state.get("admitted_at"), admission_job_started.isoformat(), "admission_to_admission_job_start")
    admission_runner_wait = _elapsed_ms(admission_run.get("created_at"), admission_job_started.isoformat(), "admission_runner_wait")
    admission_duration = _elapsed_ms(admission_job_started.isoformat(), admission_job_completed.isoformat(), "admission_job_duration")
    apply_queue_wait = _elapsed_ms(apply_run.get("created_at"), apply_run.get("run_started_at"), "apply_workflow_queue_wait")
    prepare_runner_wait = _elapsed_ms(apply_run.get("run_started_at"), prepare_started.isoformat(), "prepare_runner_wait")
    prepare_duration = _elapsed_ms(prepare_started.isoformat(), prepare_completed.isoformat(), "prepare_job_duration")

    shard_rows = []
    worker_starts = []
    worker_completions = []
    for index in range(1, expected_worker_count + 1):
        started, completed = _job_times(shard_jobs[index], f"worker_shard_{index}")
        worker_starts.append(started)
        worker_completions.append(completed)
        shard_rows.append({
            "shard_index": index,
            "started_at": started.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "completed_at": completed.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "runner_wait_ms": _elapsed_ms(apply_run.get("run_started_at"), started.isoformat(), f"worker_shard_{index}_runner_wait"),
            "start_skew_ms": None,
            "duration_ms": _elapsed_ms(started.isoformat(), completed.isoformat(), f"worker_shard_{index}_duration"),
        })
    earliest_worker_start = min(worker_starts)
    latest_worker_start = max(worker_starts)
    latest_worker_completion = max(worker_completions)
    for row in shard_rows:
        row["start_skew_ms"] = _elapsed_ms(
            earliest_worker_start.isoformat(), row["started_at"], f"worker_shard_{row['shard_index']}_start_skew"
        )

    finalizer_same_run = finalizer_run_id == apply_run_id and finalizer_attempt == apply_attempt
    finalizer_wait = (
        _elapsed_ms(latest_worker_completion.isoformat(), finalizer_started.isoformat(), "finalizer_runner_wait")
        if finalizer_same_run else None
    )
    finalizer_to_readback = _elapsed_ms(finalizer_started.isoformat(), terminal_state_readback_at, "finalizer_to_terminal_readback")
    if terminal_readback < finalizer_started:
        raise BatchTimingError("terminal read-back precedes finalizer start")

    return {
        "schema_version": 1,
        "complete": True,
        "reasons": [],
        "admission": {
            "run_id": admission_run_id,
            "run_attempt": admission_attempt,
            "workflow_path": ADMISSION_WORKFLOW_PATH,
            "created_at": admission_created.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "run_started_at": admission_started.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "job_started_at": admission_job_started.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "job_completed_at": admission_job_completed.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "request_to_job_start_ms": admission_to_job_start,
            "runner_wait_ms": admission_runner_wait,
            "job_duration_ms": admission_duration,
        },
        "apply": {
            "run_id": apply_run_id,
            "run_attempt": apply_attempt,
            "workflow_path": APPLY_WORKFLOW_PATH,
            "created_at": apply_created.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "run_started_at": apply_started.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "workflow_queue_wait_ms": apply_queue_wait,
            "prepare_job_started_at": prepare_started.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "prepare_job_completed_at": prepare_completed.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "prepare_runner_wait_ms": prepare_runner_wait,
            "prepare_job_duration_ms": prepare_duration,
        },
        "worker_shards": shard_rows,
        "finalizer": {
            "run_id": finalizer_run_id,
            "run_attempt": finalizer_attempt,
            "workflow_path": APPLY_WORKFLOW_PATH,
            "run_created_at": finalizer_created.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "run_started_at": finalizer_run_started.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "workflow_queue_wait_ms": _elapsed_ms(finalizer_created.isoformat(), finalizer_run_started.isoformat(), "finalizer_workflow_queue_wait"),
            "started_at": finalizer_started.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "completed_at": finalizer_completed.isoformat(timespec="milliseconds").replace("+00:00", "Z") if finalizer_completed else None,
            "runner_wait_after_workers_ms": finalizer_wait,
            "duration_to_terminal_readback_ms": finalizer_to_readback,
            "terminal_state_readback_at": terminal_readback.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        },
        "admission_to_terminal_readback_ms": admission_to_terminal,
        "admission_to_first_worker_start_ms": _elapsed_ms(
            admitted_at.isoformat(), earliest_worker_start.isoformat(), "admission_to_first_worker_start"
        ),
        "worker_start_skew_ms": _elapsed_ms(
            earliest_worker_start.isoformat(), latest_worker_start.isoformat(), "worker_start_skew"
        ),
    }
