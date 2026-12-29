#!/usr/bin/env python3
"""Verify the exact finalization report bytes and end-to-end capacity semantics."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from datetime import datetime

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway.batch_observability import BatchUsageError, end_to_end_capacity_qualification


def validate_stage_timing(timing: dict) -> None:
    if not isinstance(timing, dict) or timing.get("schema_version") != 1:
        raise SystemExit("Finalization stage timing schema is unsupported")
    if type(timing.get("complete")) is not bool or not isinstance(timing.get("reasons"), list):
        raise SystemExit("Finalization stage timing completeness fields are invalid")
    if any(not isinstance(reason, str) or not re.fullmatch(r"[A-Z0-9_]{3,80}", reason) for reason in timing["reasons"]):
        raise SystemExit("Finalization stage timing reason codes are invalid")

    forbidden = {"repository", "target", "url", "headers", "token", "request", "request_id", "owner", "repo", "response"}
    def inspect(value):
        if isinstance(value, dict):
            if any(str(key).casefold() in forbidden for key in value):
                raise SystemExit("Finalization stage timing contains target or request identity data")
            for nested in value.values():
                inspect(nested)
        elif isinstance(value, list):
            for nested in value:
                inspect(nested)
        elif isinstance(value, str) and re.search(r"https?://", value, re.IGNORECASE):
            raise SystemExit("Finalization stage timing contains a URL")
    inspect(timing)

    if not timing["complete"]:
        if not timing["reasons"]:
            raise SystemExit("Incomplete stage timing must explain why evidence is unavailable")
        if timing.get("admission") is not None or timing.get("apply") is not None or timing.get("finalizer") is not None:
            raise SystemExit("Incomplete stage timing must not publish partial stage objects")
        if timing.get("worker_shards") != []:
            raise SystemExit("Incomplete stage timing must not publish partial worker shards")
        if any(timing.get(key) is not None for key in (
            "admission_to_terminal_readback_ms", "admission_to_first_worker_start_ms", "worker_start_skew_ms"
        )):
            raise SystemExit("Incomplete stage timing must not substitute missing durations")
        return

    if timing["reasons"]:
        raise SystemExit("Complete stage timing must not contain failure reasons")
    admission = timing.get("admission")
    apply = timing.get("apply")
    finalizer = timing.get("finalizer")
    shards = timing.get("worker_shards")
    if not all(isinstance(item, dict) for item in (admission, apply, finalizer)):
        raise SystemExit("Complete stage timing is missing a stage object")
    if not isinstance(shards, list) or not 1 <= len(shards) <= 5:
        raise SystemExit("Complete stage timing worker shard inventory is invalid")

    def timestamp(value, label):
        if not isinstance(value, str) or not value:
            raise SystemExit(f"Stage timing {label} is missing")
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise SystemExit(f"Stage timing {label} is invalid") from exc
        if parsed.tzinfo is None:
            raise SystemExit(f"Stage timing {label} has no timezone")

    def nonnegative(value, label):
        if type(value) is not int or value < 0:
            raise SystemExit(f"Stage timing {label} is invalid")

    expected_paths = (
        (admission, ".github/workflows/gateway-inbox-batch-admission.yml"),
        (apply, ".github/workflows/gateway-inbox-batch-apply.yml"),
        (finalizer, ".github/workflows/gateway-inbox-batch-apply.yml"),
    )
    for stage, expected_path in expected_paths:
        if stage.get("workflow_path") != expected_path:
            raise SystemExit("Stage timing workflow path is invalid")

    for stage, required_times, required_durations in (
        (admission, ("created_at", "run_started_at", "job_started_at", "job_completed_at"),
         ("request_to_job_start_ms", "runner_wait_ms", "job_duration_ms")),
        (apply, ("created_at", "run_started_at", "prepare_job_started_at", "prepare_job_completed_at"),
         ("workflow_queue_wait_ms", "prepare_runner_wait_ms", "prepare_job_duration_ms")),
        (finalizer, ("run_created_at", "run_started_at", "started_at", "terminal_state_readback_at"),
         ("workflow_queue_wait_ms", "duration_to_terminal_readback_ms")),
    ):
        for key in required_times:
            timestamp(stage.get(key), key)
        for key in required_durations:
            nonnegative(stage.get(key), key)
        for key in ("run_id", "run_attempt"):
            if type(stage.get(key)) is not int or stage[key] <= 0:
                raise SystemExit(f"Stage timing {key} is invalid")
    if finalizer.get("completed_at") is not None:
        timestamp(finalizer["completed_at"], "finalizer.completed_at")
    if finalizer.get("runner_wait_after_workers_ms") is not None:
        nonnegative(finalizer["runner_wait_after_workers_ms"], "finalizer.runner_wait_after_workers_ms")

    indices = []
    for shard in shards:
        if not isinstance(shard, dict):
            raise SystemExit("Stage timing worker shard is invalid")
        index = shard.get("shard_index")
        if type(index) is not int or not 1 <= index <= 5:
            raise SystemExit("Stage timing worker shard index is invalid")
        indices.append(index)
        for key in ("started_at", "completed_at"):
            timestamp(shard.get(key), f"worker_shard.{key}")
        for key in ("runner_wait_ms", "start_skew_ms", "duration_ms"):
            nonnegative(shard.get(key), f"worker_shard.{key}")
    if sorted(indices) != list(range(1, len(shards) + 1)):
        raise SystemExit("Stage timing worker shard indices are not contiguous")
    for key in ("admission_to_terminal_readback_ms", "admission_to_first_worker_start_ms", "worker_start_skew_ms"):
        nonnegative(timing.get(key), key)


def validate_report(report: dict) -> dict:
    required = {
        "schema_version", "status", "batch_id", "manifest_digest", "run_id", "run_attempt",
        "subrequest_count", "succeeded_count", "failed_count", "unresolved_count",
        "admitted_at", "finalized_at", "terminal_state_readback_at",
        "end_to_end_elapsed_ms", "observed_requests_per_minute",
        "capacity_qualified", "capacity_qualification_reasons", "final_result_digest", "api_usage", "stage_timing",
    }
    if not isinstance(report, dict) or not required.issubset(report):
        raise SystemExit("Finalization report artifact is incomplete")
    if report["schema_version"] != 2:
        raise SystemExit("Finalization report schema version is unsupported")
    if report["status"] not in {"COMPLETED", "MANUAL_REVIEW"}:
        raise SystemExit("Finalization report status is invalid")
    if any(not isinstance(report[name], str) or not report[name] for name in ("admitted_at", "finalized_at", "terminal_state_readback_at")):
        raise SystemExit("Finalization report timestamps are missing")
    if not re.fullmatch(r"gateway-batch-[0-9]{8}-[a-z0-9]{8,24}", str(report["batch_id"])):
        raise SystemExit("Finalization report batch identity is invalid")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", str(report["manifest_digest"])):
        raise SystemExit("Finalization report manifest digest is invalid")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", str(report["final_result_digest"])):
        raise SystemExit("Finalization report final digest is invalid")

    counts = [report[name] for name in ("subrequest_count", "succeeded_count", "failed_count", "unresolved_count")]
    if any(type(value) is not int or value < 0 for value in counts):
        raise SystemExit("Finalization report counts are invalid")
    if sum(counts[1:]) != counts[0]:
        raise SystemExit("Finalization report outcome counts do not reconcile")

    validate_stage_timing(report.get("stage_timing"))
    if report["stage_timing"]["complete"] and report["stage_timing"]["admission_to_terminal_readback_ms"] != report.get("end_to_end_elapsed_ms"):
        raise SystemExit("Stage timing does not reconcile to the end-to-end capacity window")

    usage = report.get("api_usage")
    if not isinstance(usage, dict) or usage.get("schema_version") != 1:
        raise SystemExit("Finalization report API usage summary is missing")
    usage_counts = (
        usage.get("logical_request_count"),
        usage.get("usage_snapshot_count"),
        usage.get("missing_usage_count"),
        usage.get("zero_request_snapshot_count"),
        usage.get("request_count"),
        usage.get("elapsed_ms"),
    )
    if any(type(value) is not int or value < 0 for value in usage_counts):
        raise SystemExit("Finalization report API usage counts are invalid")
    if usage_counts[0] != report["subrequest_count"] or usage_counts[1] + usage_counts[2] != usage_counts[0]:
        raise SystemExit("Finalization report API usage does not reconcile to logical requests")
    if not isinstance(usage.get("groups"), list) or not isinstance(usage.get("rate_limits"), list):
        raise SystemExit("Finalization report API usage aggregates are malformed")
    if usage.get("elapsed_ms_semantics") != "sum_of_per_request_http_elapsed_ms_not_wall_clock":
        raise SystemExit("API elapsed time semantics are ambiguous")
    if type(usage.get("telemetry_complete")) is not bool or type(usage.get("secondary_rate_limit_observed")) is not bool:
        raise SystemExit("API telemetry qualification fields are invalid")
    if "capacity_qualified" in usage:
        raise SystemExit("API telemetry completeness must not be labeled as capacity qualification")
    expected_telemetry = (
        usage["missing_usage_count"] == 0
        and usage["zero_request_snapshot_count"] == 0
        and usage["usage_snapshot_count"] == usage["logical_request_count"]
    )
    if usage["telemetry_complete"] != expected_telemetry:
        raise SystemExit("API telemetry completeness does not match snapshot counts")
    expected_secondary = (
        any(item.get("secondary_rate_limit") is True for item in usage["groups"])
        or any(item.get("secondary_rate_limit") is True for item in usage["rate_limits"])
    )
    if usage["secondary_rate_limit_observed"] != expected_secondary:
        raise SystemExit("Secondary-rate-limit summary does not match its evidence")

    if type(report.get("capacity_qualified")) is not bool or not isinstance(report.get("capacity_qualification_reasons"), list):
        raise SystemExit("End-to-end capacity qualification fields are invalid")
    try:
        qualification = end_to_end_capacity_qualification(
            admitted_at=report["admitted_at"],
            terminal_state_readback_at=report["terminal_state_readback_at"],
            logical_request_count=report["subrequest_count"],
            telemetry_complete=usage["telemetry_complete"],
            succeeded_count=report["succeeded_count"],
            failed_count=report["failed_count"],
            unresolved_count=report["unresolved_count"],
            secondary_rate_limit_observed=usage["secondary_rate_limit_observed"],
        )
    except BatchUsageError as exc:
        raise SystemExit(str(exc)) from exc
    if report["end_to_end_elapsed_ms"] != qualification["end_to_end_elapsed_ms"]:
        raise SystemExit("End-to-end elapsed time does not match admission/read-back timestamps")
    if report["observed_requests_per_minute"] != qualification["observed_requests_per_minute"]:
        raise SystemExit("Observed request rate does not match the end-to-end time window")
    if report["capacity_qualified"] != qualification["capacity_qualified"]:
        raise SystemExit("Capacity qualification does not match end-to-end throughput and terminal outcomes")
    if report["capacity_qualification_reasons"] != qualification["capacity_qualification_reasons"]:
        raise SystemExit("Capacity qualification reasons do not match the evidence")

    return {
        "status": "ARTIFACT_READBACK_VERIFIED",
        "batch_id": report["batch_id"],
        "final_status": report["status"],
        "end_to_end_elapsed_ms": qualification["end_to_end_elapsed_ms"],
        "observed_requests_per_minute": qualification["observed_requests_per_minute"],
        "capacity_qualified": qualification["capacity_qualified"],
        "stage_timing_complete": report["stage_timing"]["complete"],
        "stage_timing_reasons": report["stage_timing"]["reasons"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-file", required=True)
    args = parser.parse_args()
    expected = os.environ.get("EXPECTED_REPORT_SHA", "")
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise SystemExit("Expected finalization report digest is unavailable")
    path = Path(args.report_file)
    raw = path.read_bytes()
    actual = hashlib.sha256(raw).hexdigest()
    if actual != expected:
        raise SystemExit("Finalization report artifact read-back digest mismatch")
    report = json.loads(raw.decode("utf-8"))
    summary = validate_report(report)
    summary["report_sha256"] = actual
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
