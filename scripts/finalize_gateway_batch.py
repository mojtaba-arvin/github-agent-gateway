#!/usr/bin/env python3
"""Verify batch worker artifacts, reconcile every subrequest, and freeze one final state."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import urllib.error
import urllib.request

from gateway.batch_lifecycle import (
    BATCH_STATE_MARKER,
    BatchLifecycleError,
    correlate_batch_dispatch,
    finalize_batch_state,
    mark_unleased_subrequest_unresolved,
    mark_batch_dispatch_ambiguous,
    mark_subrequest_unresolved,
    parse_batch_state,
    record_subrequest_result,
    render_batch_state,
)
from gateway.batch_request import parse_batch_body
from gateway.batch_observability import (
    aggregate_api_usage,
    end_to_end_capacity_qualification,
    canonical_digest as usage_digest,
    normalize_api_usage_snapshot,
)
from gateway.batch_timing import (
    BatchTimingError,
    build_stage_timing,
    incomplete_stage_timing,
)


API = "https://api.github.com"
TRUSTED_STATE_AUTHORS = {"github-actions[bot]", "mojtaba-repository-automation[bot]"}


def api(token: str, method: str, path: str, payload=None):
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        API + path,
        data=data,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "github-agent-gateway-batch-finalizer",
            **({"Content-Type": "application/json"} if data is not None else {}),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read(1_000_001)
            if len(raw) > 1_000_000:
                raise RuntimeError("Gateway API response exceeded finalizer bound")
            return json.loads(raw.decode("utf-8")) if raw else {}
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError, TypeError):
        raise RuntimeError("Gateway batch finalization API operation failed") from None


def fetch_workflow_attempt(token: str, repository: str, run_id: int, run_attempt: int):
    if type(run_id) is not int or run_id <= 0 or type(run_attempt) is not int or run_attempt <= 0:
        raise RuntimeError("exact workflow run identity is invalid")
    run = api(token, "GET", f"/repos/{repository}/actions/runs/{run_id}/attempts/{run_attempt}")
    jobs_payload = api(
        token, "GET",
        f"/repos/{repository}/actions/runs/{run_id}/attempts/{run_attempt}/jobs?per_page=100",
    )
    if not isinstance(run, dict) or not isinstance(jobs_payload, dict):
        raise RuntimeError("exact workflow run metadata is incomplete")
    jobs = jobs_payload.get("jobs")
    total_count = jobs_payload.get("total_count")
    if not isinstance(jobs, list) or type(total_count) is not int or total_count != len(jobs) or total_count > 100:
        raise RuntimeError("exact workflow job inventory is incomplete")
    return run, jobs


def collect_stage_timing(
    token: str,
    repository: str,
    state: dict,
    *,
    current_run_id: int,
    current_run_attempt: int,
    expected_worker_count: int,
    terminal_state_readback_at: str,
) -> dict:
    admission_run_id = state.get("admission_run_id")
    admission_run_attempt = state.get("admission_run_attempt")
    source_run_text = state.get("dispatch_run_id")
    source_run_attempt = state.get("dispatch_run_attempt")
    if (
        type(admission_run_id) is not int or admission_run_id <= 0
        or type(admission_run_attempt) is not int or admission_run_attempt <= 0
    ):
        return incomplete_stage_timing("ADMISSION_RUN_ID_UNAVAILABLE")
    if not isinstance(source_run_text, str) or not source_run_text.isdigit() or type(source_run_attempt) is not int or source_run_attempt <= 0:
        return incomplete_stage_timing("APPLY_RUN_ID_UNAVAILABLE")
    source_run_id = int(source_run_text)
    try:
        admission_run, admission_jobs = fetch_workflow_attempt(
            token, repository, admission_run_id, admission_run_attempt
        )
        apply_run, apply_jobs = fetch_workflow_attempt(
            token, repository, source_run_id, source_run_attempt
        )
        if current_run_id == source_run_id and current_run_attempt == source_run_attempt:
            finalizer_run, finalizer_jobs = apply_run, apply_jobs
        else:
            finalizer_run, finalizer_jobs = fetch_workflow_attempt(
                token, repository, current_run_id, current_run_attempt
            )
        return build_stage_timing(
            state=state,
            admission_run=admission_run,
            admission_jobs=admission_jobs,
            apply_run=apply_run,
            apply_jobs=apply_jobs,
            finalizer_run=finalizer_run,
            finalizer_jobs=finalizer_jobs,
            expected_worker_count=expected_worker_count,
            terminal_state_readback_at=terminal_state_readback_at,
        )
    except BatchTimingError:
        return incomplete_stage_timing("WORKFLOW_TIMING_VALIDATION_FAILED")
    except (RuntimeError, ValueError, TypeError):
        return incomplete_stage_timing("WORKFLOW_TIMING_READBACK_UNAVAILABLE")


def latest_state_with_timestamp(token: str, repository: str, issue_number: int, batch):
    comments = []
    for page in range(1, 21):
        payload = api(token, "GET", f"/repos/{repository}/issues/{issue_number}/comments?per_page=100&page={page}")
        if not isinstance(payload, list) or len(payload) > 100:
            raise RuntimeError("Gateway batch state history is incomplete")
        comments.extend(payload)
        if len(payload) < 100:
            break
    else:
        raise RuntimeError("Gateway batch state history exceeds finalizer bound")
    states = []
    for comment in comments:
        author = comment.get("user") if isinstance(comment, dict) else None
        login = author.get("login") if isinstance(author, dict) else None
        body = comment.get("body") if isinstance(comment, dict) else None
        if login not in TRUSTED_STATE_AUTHORS or not isinstance(body, str) or not body.startswith(BATCH_STATE_MARKER):
            continue
        state = parse_batch_state(body)
        if (
            state.get("issue_number") != issue_number
            or state.get("batch_id") != batch.batch_id
            or state.get("manifest_digest") != batch.manifest_digest
        ):
            raise RuntimeError("Gateway batch state history does not match manifest")
        created_at = comment.get("created_at")
        if not isinstance(created_at, str):
            raise RuntimeError("Gateway batch state comment timestamp is invalid")
        states.append((state, created_at))
    if not states:
        raise RuntimeError("Gateway batch has no trusted state marker")
    return states[-1]


def latest_state(token: str, repository: str, issue_number: int, batch):
    return latest_state_with_timestamp(token, repository, issue_number, batch)[0]


def append_state(token: str, repository: str, issue_number: int, state: dict) -> str:
    marker = render_batch_state(state)
    created = api(token, "POST", f"/repos/{repository}/issues/{issue_number}/comments", {"body": marker})
    comment_id = created.get("id") if isinstance(created, dict) else None
    if type(comment_id) is not int or comment_id <= 0:
        raise RuntimeError("Gateway batch final state write returned no comment identity")
    readback = api(token, "GET", f"/repos/{repository}/issues/comments/{comment_id}")
    author = readback.get("user") if isinstance(readback, dict) else None
    if (
        not isinstance(readback, dict)
        or readback.get("body") != marker
        or not isinstance(author, dict)
        or author.get("login") not in TRUSTED_STATE_AUTHORS
    ):
        raise RuntimeError("Gateway batch final state read-back failed")
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def build_finalization_report(
    state: dict,
    usage_summary: dict,
    *,
    run_id: int,
    run_attempt: int,
    terminal_state_readback_at: str,
    stage_timing: dict | None = None,
) -> dict:
    succeeded = sum(1 for item in state["subrequests"] if item["status"] == "succeeded")
    failed = sum(1 for item in state["subrequests"] if item["status"] == "failed")
    unresolved = sum(1 for item in state["subrequests"] if item["status"] == "unresolved")
    qualification = end_to_end_capacity_qualification(
        admitted_at=state.get("admitted_at"),
        terminal_state_readback_at=terminal_state_readback_at,
        logical_request_count=len(state["subrequests"]),
        telemetry_complete=usage_summary["telemetry_complete"],
        succeeded_count=succeeded,
        failed_count=failed,
        unresolved_count=unresolved,
        secondary_rate_limit_observed=usage_summary["secondary_rate_limit_observed"],
    )
    return {
        "schema_version": 2,
        "status": state["status"].upper(),
        "batch_id": state["batch_id"],
        "manifest_digest": state["manifest_digest"],
        "run_id": run_id,
        "run_attempt": run_attempt,
        "subrequest_count": len(state["subrequests"]),
        "succeeded_count": succeeded,
        "failed_count": failed,
        "unresolved_count": unresolved,
        "admitted_at": state.get("admitted_at"),
        "finalized_at": state.get("finalized_at"),
        "terminal_state_readback_at": terminal_state_readback_at,
        "stage_timing": stage_timing or incomplete_stage_timing("STAGE_TIMING_NOT_COLLECTED"),
        "final_result_digest": state["final_result_digest"],
        "api_usage": usage_summary,
        **qualification,
    }


def digest(value: dict) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def load_worker_artifacts(directory: Path) -> tuple[list[dict], bool]:
    artifacts = []
    invalid = False
    for path in sorted(directory.glob("target-results-*.json")):
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            invalid = True
            continue
        if not isinstance(item, dict):
            invalid = True
            continue
        artifacts.append(item)
    return artifacts, invalid





def verify_completed_source_artifacts(
    state: dict,
    artifacts: list[dict],
    invalid_artifact: bool,
    *,
    issue_number: int,
    run_id: int,
    run_attempt: int,
) -> dict[str, dict]:
    """Verify source-run artifacts against an already-terminal durable batch state.

    This path is read-only: it does not lease, record, finalize, or replay target
    requests. It only reconstructs allowlisted usage telemetry from exact evidence.
    """
    if invalid_artifact:
        raise RuntimeError("source-run artifacts contain invalid JSON or artifact records")
    if state.get("status") != "completed" or not state.get("finalized_at"):
        raise RuntimeError("finalization-only recovery requires an already-terminal batch state")
    expected_items = state.get("subrequests")
    if not isinstance(expected_items, list) or not expected_items:
        raise RuntimeError("terminal batch state has no subrequest inventory")
    expected_by_id = {}
    for item in expected_items:
        if not isinstance(item, dict) or not isinstance(item.get("request_id"), str):
            raise RuntimeError("terminal batch state has an invalid request inventory")
        if item["request_id"] in expected_by_id:
            raise RuntimeError("terminal batch state repeats a request identity")
        if item.get("status") not in {"succeeded", "failed"}:
            raise RuntimeError("terminal batch state contains a nonterminal request")
        expected_by_id[item["request_id"]] = item

    by_request: dict[str, list[tuple[dict, dict]]] = {}
    for artifact in artifacts:
        if (
            artifact.get("schema_version") != 1
            or artifact.get("batch_id") != state.get("batch_id")
            or artifact.get("manifest_digest") != state.get("manifest_digest")
            or artifact.get("issue_number") != issue_number
            or artifact.get("dispatch_run_id") != run_id
            or artifact.get("dispatch_run_attempt") != run_attempt
            or not isinstance(artifact.get("repository"), str)
            or not isinstance(artifact.get("worker_id"), str)
            or not isinstance(artifact.get("results"), list)
        ):
            raise RuntimeError("source-run artifact identity does not match terminal batch state")
        for result in artifact["results"]:
            if not isinstance(result, dict) or not isinstance(result.get("request_id"), str):
                raise RuntimeError("source-run artifact contains an invalid request result")
            by_request.setdefault(result["request_id"], []).append((artifact, result))

    if set(by_request) != set(expected_by_id):
        raise RuntimeError("source-run artifacts do not exactly cover terminal batch requests")

    usage_by_request: dict[str, dict] = {}
    for request_id, expected in expected_by_id.items():
        matches = by_request[request_id]
        if len(matches) != 1:
            raise RuntimeError("source-run artifacts contain a missing or duplicate request result")
        artifact, result = matches[0]
        expected_worker_id = expected.get("result_worker_id") or expected.get("worker_id")
        if (
            not isinstance(expected_worker_id, str)
            or not expected_worker_id
            or artifact.get("repository", "").casefold() != expected.get("repository", "").casefold()
            or artifact.get("worker_id") != expected_worker_id
            or result.get("request_digest") != expected.get("request_digest")
            or result.get("worker_id") != expected_worker_id
            or result.get("operation") != expected.get("operation")
            or result.get("status") != expected.get("status")
            or result.get("result_digest") != expected.get("result_digest")
            or result.get("completed_at") != expected.get("completed_at")
        ):
            raise RuntimeError("source-run request evidence does not match terminal batch state")

        evidence = {
            key: result.get(key)
            for key in (
                "request_id", "request_digest", "operation", "status",
                "raw_result_digest", "error_code", "api_usage_status", "api_usage_digest",
            )
        }
        if (
            evidence.get("status") not in {"succeeded", "failed"}
            or evidence.get("api_usage_status") not in {"present", "missing", "invalid"}
            or not isinstance(evidence.get("api_usage_digest"), str)
            or result.get("result_digest") != digest(evidence)
            or not isinstance(result.get("completed_at"), str)
        ):
            raise RuntimeError("source-run request result digest is invalid")

        if evidence["api_usage_status"] == "present":
            try:
                normalized_usage = normalize_api_usage_snapshot(
                    result.get("api_usage"),
                    expected_operation=expected["operation"],
                )
                if usage_digest(normalized_usage) == evidence["api_usage_digest"]:
                    usage_by_request[request_id] = normalized_usage
            except (TypeError, ValueError):
                # Preserve the verified read result, but exclude invalid telemetry
                # from capacity qualification just as the normal finalizer does.
                pass

    return usage_by_request


def resolve_source_run_identity(
    source_run_id: int | None,
    source_run_attempt: int | None,
    environment: dict[str, str],
) -> tuple[int, int]:
    """Resolve the exact Apply run whose artifacts are being finalized."""
    if (source_run_id is None) != (source_run_attempt is None):
        raise RuntimeError("source run ID and attempt must be supplied together")
    if source_run_id is not None and source_run_attempt is not None:
        if type(source_run_id) is not int or type(source_run_attempt) is not int:
            raise RuntimeError("source workflow run identity must use integer values")
        run_id, run_attempt = source_run_id, source_run_attempt
    else:
        try:
            run_id = int(environment.get("GITHUB_RUN_ID", "0") or "0")
            run_attempt = int(environment.get("GITHUB_RUN_ATTEMPT", "0") or "0")
        except (TypeError, ValueError) as exc:
            raise RuntimeError("current workflow run identity is invalid") from exc
    if run_id <= 0 or run_attempt <= 0:
        raise RuntimeError("source workflow run identity must be positive")
    return run_id, run_attempt


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--issue-number", type=int, required=True)
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--manifest-digest", required=True)
    parser.add_argument("--artifact-dir", default="gateway-batch-artifacts")
    parser.add_argument("--report-file", default="gateway-batch-finalization-report.json")
    parser.add_argument("--source-run-id", type=int)
    parser.add_argument("--source-run-attempt", type=int)
    parser.add_argument("--finalization-only", action="store_true")
    args = parser.parse_args()
    token = os.environ.get("GH_TOKEN", "")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if args.finalization_only and (args.source_run_id is None or args.source_run_attempt is None):
        raise SystemExit("finalization-only recovery requires an exact source run ID and attempt")
    try:
        run_id, run_attempt = resolve_source_run_identity(
            args.source_run_id, args.source_run_attempt, os.environ
        )
        current_run_id, current_run_attempt = resolve_source_run_identity(None, None, os.environ)
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc
    if not token or "/" not in repository:
        raise SystemExit("Gateway batch finalizer context is incomplete")

    issue = api(token, "GET", f"/repos/{repository}/issues/{args.issue_number}")
    batch = parse_batch_body(issue.get("body", "") if isinstance(issue, dict) else "")
    if batch.batch_id != args.batch_id or batch.manifest_digest != args.manifest_digest:
        raise SystemExit("Gateway batch manifest identity changed before finalization")
    state, state_comment_created_at = latest_state_with_timestamp(token, repository, args.issue_number, batch)

    if state.get("dispatch_outcome") == "authorized" and state.get("status") == "dispatching":
        state = correlate_batch_dispatch(
            state,
            batch_digest=args.manifest_digest,
            dispatch_key=state.get("dispatch_key", ""),
            run_id=run_id,
            run_attempt=run_attempt,
        )
        completed_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        for item in list(state["subrequests"]):
            if item.get("status") == "pending":
                state = mark_unleased_subrequest_unresolved(
                    state,
                    batch_digest=args.manifest_digest,
                    dispatch_run_id=run_id,
                    dispatch_run_attempt=run_attempt,
                    request_id=item["request_id"],
                    reason_code="PREPARE_FAILED_BEFORE_LEASE",
                    completed_at=completed_at,
                )
        state = finalize_batch_state(state, finalized_at=completed_at)
        terminal_state_readback_at = append_state(token, repository, args.issue_number, state)
        usage_summary = aggregate_api_usage(
            [],
            logical_request_count=len(state["subrequests"]),
            missing_usage_count=len(state["subrequests"]),
        )
        report = build_finalization_report(
            state,
            usage_summary,
            run_id=run_id,
            run_attempt=run_attempt,
            terminal_state_readback_at=terminal_state_readback_at,
            stage_timing=collect_stage_timing(
                token, repository, state,
                current_run_id=current_run_id,
                current_run_attempt=current_run_attempt,
                expected_worker_count=min(batch.worker_count, len(batch.target_groups())),
                terminal_state_readback_at=terminal_state_readback_at,
            ),
        )
    elif (
        state.get("status") == "running"
        and state.get("dispatch_outcome") == "dispatched"
        and state.get("dispatch_run_id") == str(run_id)
        and state.get("dispatch_run_attempt") == run_attempt
    ):
        artifacts, invalid_artifact = load_worker_artifacts(Path(args.artifact_dir))
        by_request: dict[str, list[tuple[dict, dict]]] = {}
        usage_by_request: dict[str, dict] = {}
        for artifact in artifacts:
            if (
                artifact.get("schema_version") != 1
                or artifact.get("batch_id") != args.batch_id
                or artifact.get("manifest_digest") != args.manifest_digest
                or artifact.get("issue_number") != args.issue_number
                or artifact.get("dispatch_run_id") != run_id
                or artifact.get("dispatch_run_attempt") != run_attempt
                or not isinstance(artifact.get("repository"), str)
                or not isinstance(artifact.get("worker_id"), str)
                or not isinstance(artifact.get("results"), list)
            ):
                invalid_artifact = True
                continue
            for result in artifact["results"]:
                if isinstance(result, dict) and isinstance(result.get("request_id"), str):
                    by_request.setdefault(result["request_id"], []).append((artifact, result))
                else:
                    invalid_artifact = True

        expected_by_id = {item["request_id"]: item for item in state["subrequests"]}
        for request_id, matches in by_request.items():
            expected = expected_by_id.get(request_id)
            if expected is None or any(
                artifact.get("repository", "").casefold() != expected["repository"].casefold()
                or artifact.get("worker_id") != expected.get("worker_id")
                for artifact, _ in matches
            ):
                invalid_artifact = True

        if invalid_artifact:
            for item in list(state["subrequests"]):
                if item.get("status") == "leased":
                    state = mark_subrequest_unresolved(
                        state,
                        batch_digest=args.manifest_digest,
                        dispatch_run_id=run_id,
                        dispatch_run_attempt=run_attempt,
                        request_id=item["request_id"],
                        expected_worker_id=item["worker_id"],
                        reason_code="INVALID_ARTIFACT_IDENTITY",
                    )

        for item in list(state["subrequests"]):
            if item.get("status") != "leased" or invalid_artifact:
                continue
            matches = by_request.get(item["request_id"], [])
            reason = ""
            if len(matches) != 1:
                reason = "MISSING_OR_DUPLICATE_RESULT"
            else:
                artifact, result = matches[0]
                if (
                    artifact.get("repository", "").casefold() != item["repository"].casefold()
                    or artifact.get("worker_id") != item.get("worker_id")
                    or result.get("request_digest") != item.get("request_digest")
                    or result.get("worker_id") != item.get("worker_id")
                ):
                    reason = "RESULT_IDENTITY_MISMATCH"
            if reason:
                state = mark_subrequest_unresolved(
                    state,
                    batch_digest=args.manifest_digest,
                    dispatch_run_id=run_id,
                    dispatch_run_attempt=run_attempt,
                    request_id=item["request_id"],
                    expected_worker_id=item["worker_id"],
                    reason_code=reason,
                )
                continue

            artifact, result = matches[0]
            evidence = {
                key: result.get(key)
                for key in (
                    "request_id", "request_digest", "operation", "status",
                    "raw_result_digest", "error_code", "api_usage_status", "api_usage_digest",
                )
            }
            if (
                evidence.get("status") not in {"succeeded", "failed", "unresolved"}
                or evidence.get("api_usage_status") not in {"present", "missing", "invalid"}
                or not isinstance(evidence.get("api_usage_digest"), str)
                or result.get("result_digest") != digest(evidence)
                or not isinstance(result.get("completed_at"), str)
            ):
                state = mark_subrequest_unresolved(
                    state,
                    batch_digest=args.manifest_digest,
                    dispatch_run_id=run_id,
                    dispatch_run_attempt=run_attempt,
                    request_id=item["request_id"],
                    expected_worker_id=item["worker_id"],
                    reason_code="RESULT_DIGEST_INVALID",
                )
                continue
            if evidence["api_usage_status"] == "present":
                try:
                    normalized_usage = normalize_api_usage_snapshot(
                        result.get("api_usage"),
                        expected_operation=item["operation"],
                    )
                    if usage_digest(normalized_usage) == evidence["api_usage_digest"]:
                        usage_by_request[item["request_id"]] = normalized_usage
                except (TypeError, ValueError):
                    pass
            elif result.get("api_usage") is not None or evidence["api_usage_digest"] != "":
                # Invalid telemetry does not invalidate a verified read result, but it
                # is excluded from capacity qualification and recorded as missing.
                pass
            state = record_subrequest_result(
                state,
                batch_digest=args.manifest_digest,
                dispatch_run_id=run_id,
                dispatch_run_attempt=run_attempt,
                request_id=item["request_id"],
                worker_id=item["worker_id"],
                status=evidence["status"],
                result=evidence,
                result_digest=result["result_digest"],
                completed_at=result["completed_at"],
            )

        completed_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        for item in list(state["subrequests"]):
            if item.get("status") == "pending":
                state = mark_unleased_subrequest_unresolved(
                    state,
                    batch_digest=args.manifest_digest,
                    dispatch_run_id=run_id,
                    dispatch_run_attempt=run_attempt,
                    request_id=item["request_id"],
                    reason_code="PENDING_AFTER_MATRIX_COMPLETION",
                    completed_at=completed_at,
                )
        state = finalize_batch_state(state, finalized_at=completed_at)
        terminal_state_readback_at = append_state(token, repository, args.issue_number, state)
        usage_summary = aggregate_api_usage(
            usage_by_request.values(),
            logical_request_count=len(state["subrequests"]),
            missing_usage_count=len(state["subrequests"]) - len(usage_by_request),
        )
        report = build_finalization_report(
            state,
            usage_summary,
            run_id=run_id,
            run_attempt=run_attempt,
            terminal_state_readback_at=terminal_state_readback_at,
            stage_timing=collect_stage_timing(
                token, repository, state,
                current_run_id=current_run_id,
                current_run_attempt=current_run_attempt,
                expected_worker_count=min(batch.worker_count, len(batch.target_groups())),
                terminal_state_readback_at=terminal_state_readback_at,
            ),
        )
    elif (
        args.finalization_only
        and state.get("status") == "completed"
        and state.get("dispatch_outcome") == "dispatched"
        and state.get("dispatch_run_id") == str(run_id)
        and state.get("dispatch_run_attempt") == run_attempt
    ):
        try:
            state = finalize_batch_state(state, finalized_at=state.get("finalized_at", ""))
            artifacts, invalid_artifact = load_worker_artifacts(Path(args.artifact_dir))
            usage_by_request = verify_completed_source_artifacts(
                state,
                artifacts,
                invalid_artifact,
                issue_number=args.issue_number,
                run_id=run_id,
                run_attempt=run_attempt,
            )
        except (BatchLifecycleError, RuntimeError) as exc:
            raise SystemExit(str(exc)) from exc
        usage_summary = aggregate_api_usage(
            usage_by_request.values(),
            logical_request_count=len(state["subrequests"]),
            missing_usage_count=len(state["subrequests"]) - len(usage_by_request),
        )
        report = build_finalization_report(
            state,
            usage_summary,
            run_id=run_id,
            run_attempt=run_attempt,
            terminal_state_readback_at=state_comment_created_at,
            stage_timing=collect_stage_timing(
                token, repository, state,
                current_run_id=current_run_id,
                current_run_attempt=current_run_attempt,
                expected_worker_count=min(batch.worker_count, len(batch.target_groups())),
                terminal_state_readback_at=state_comment_created_at,
            ),
        )
    else:
        raise SystemExit("Gateway batch finalizer run does not match the durable dispatch state")

    Path(args.report_file).write_text(json.dumps(report, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
