"""Pure, fail-closed state transitions for Gateway Batch v1 execution.

This module deliberately performs no GitHub I/O. The serialized queue writer owns
persisting returned state; workers may only submit immutable result evidence.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import base64
import binascii
import hashlib
import json
import re
import zlib
from typing import Any

from gateway.batch_request import GatewayBatch
from gateway.api_contract import TaskError, strict_json_loads

BATCH_STATE_MARKER = "gateway-batch-state:v1"
STATE_COMPRESSION_HEADER = "encoding:zlib+base64"
STATE_COMPRESSION_THRESHOLD_BYTES = 24_000
MAX_BATCH_STATE_UNCOMPRESSED_BYTES = 512_000
ACTIVE_STATUSES = frozenset({"pending", "leased"})
TERMINAL_STATUSES = frozenset({"succeeded", "failed", "deferred", "cancelled", "unresolved"})
ALL_STATUSES = ACTIVE_STATUSES | TERMINAL_STATUSES


class BatchLifecycleError(ValueError):
    """A batch state transition violates identity, lease, or replay invariants."""


def _utc(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError) as exc:
        raise BatchLifecycleError("timestamp must be ISO-8601 with timezone") from exc
    if parsed.tzinfo is None:
        raise BatchLifecycleError("timestamp must include timezone")
    return parsed.astimezone(timezone.utc)


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _subrequest_digest(item: Any) -> str:
    request = item.request
    payload = {
        "schema_version": 1,
        "request_id": request.request_id,
        "operation": request.operation,
        "target": {"repository": request.repository},
        "params": request.params,
    }
    return "sha256:" + hashlib.sha256(_canonical(payload)).hexdigest()


def create_batch_state(
    batch: GatewayBatch,
    *,
    issue_number: int,
    gateway_sha: str,
    admitted_at: str,
    admission_run_id: int = 0,
    admission_run_attempt: int = 0,
    admission_workflow_ref: str = "",
) -> dict[str, Any]:
    """Create the initial state for a validated immutable batch manifest."""
    if type(issue_number) is not int or issue_number <= 0:
        raise BatchLifecycleError("issue_number must be a positive integer")
    if not isinstance(gateway_sha, str) or len(gateway_sha) != 40 or any(c not in "0123456789abcdef" for c in gateway_sha):
        raise BatchLifecycleError("gateway_sha must be a full lowercase commit SHA")
    _utc(admitted_at)
    subrequests = []
    for item in batch.subrequests:
        subrequests.append({
            "request_id": item.request.request_id,
            "request_digest": _subrequest_digest(item),
            "idempotency_key": item.idempotency_key,
            "repository": item.request.repository,
            "operation": item.request.operation,
            "status": "pending",
            "attempt": 0,
            "retry_safe": False,
            "retry_at": "",
            "lease_until": "",
            "worker_id": "",
            "result_digest": "",
        })
    return {
        "schema_version": 1,
        "batch_id": batch.batch_id,
        "manifest_digest": batch.manifest_digest,
        "issue_number": issue_number,
        "gateway_sha": gateway_sha,
        "admitted_at": admitted_at,
        "admission_run_id": admission_run_id,
        "admission_run_attempt": admission_run_attempt,
        "admission_workflow_ref": admission_workflow_ref,
        "status": "pending",
        "dispatch_key": "",
        "dispatch_authorized_at": "",
        "dispatch_attempt": 0,
        "dispatch_outcome": "not_started",
        "dispatch_run_id": "",
        "dispatch_run_attempt": 0,
        "lease_until": "",
        "subrequests": subrequests,
        "finalized_at": "",
        "final_result_digest": "",
    }


def _validate_state(state: dict[str, Any]) -> None:
    if not isinstance(state, dict) or state.get("schema_version") != 1:
        raise BatchLifecycleError("unsupported batch state")
    if not isinstance(state.get("batch_id"), str) or not isinstance(state.get("manifest_digest"), str):
        raise BatchLifecycleError("batch state identity is incomplete")
    if not re.fullmatch(r"gateway-batch-[0-9]{8}-[a-z0-9]{8,24}", state["batch_id"]):
        raise BatchLifecycleError("batch state ID is invalid")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", state["manifest_digest"]):
        raise BatchLifecycleError("batch state manifest digest is invalid")
    if type(state.get("issue_number")) is not int or state["issue_number"] <= 0:
        raise BatchLifecycleError("batch state Issue number is invalid")
    if not isinstance(state.get("gateway_sha"), str) or not re.fullmatch(r"[0-9a-f]{40}", state["gateway_sha"]):
        raise BatchLifecycleError("batch state Gateway SHA is invalid")
    admission_run_id = state.get("admission_run_id", 0)
    admission_run_attempt = state.get("admission_run_attempt", 0)
    admission_workflow_ref = state.get("admission_workflow_ref", "")
    legacy_admission_identity = (
        type(admission_run_id) is int and admission_run_id == 0
        and type(admission_run_attempt) is int and admission_run_attempt == 0
        and admission_workflow_ref == ""
    )
    valid_admission_identity = (
        type(admission_run_id) is int and admission_run_id > 0
        and type(admission_run_attempt) is int and admission_run_attempt > 0
        and isinstance(admission_workflow_ref, str)
        and re.fullmatch(
            r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/\.github/workflows/gateway-inbox-batch-admission\.yml@refs/heads/main",
            admission_workflow_ref,
        ) is not None
    )
    if not (legacy_admission_identity or valid_admission_identity):
        raise BatchLifecycleError("batch admission workflow identity is invalid")
    if state.get("status") not in {"pending", "dispatching", "running", "completed", "manual_review"}:
        raise BatchLifecycleError("batch state status is invalid")
    if not isinstance(state.get("dispatch_run_id"), str) or type(state.get("dispatch_run_attempt")) is not int:
        raise BatchLifecycleError("batch dispatch identity is invalid")
    if not isinstance(state.get("dispatch_key"), str) or type(state.get("dispatch_attempt")) is not int:
        raise BatchLifecycleError("batch dispatch authorization identity is invalid")
    if state.get("dispatch_outcome") not in {"not_started", "authorized", "dispatched", "ambiguous"}:
        raise BatchLifecycleError("batch dispatch outcome is invalid")
    items = state.get("subrequests")
    if not isinstance(items, list) or not 1 <= len(items) <= 100:
        raise BatchLifecycleError("batch state must contain between 1 and 100 subrequests")
    seen: set[str] = set()
    seen_keys: set[str] = set()
    for item in items:
        if not isinstance(item, dict) or item.get("status") not in ALL_STATUSES:
            raise BatchLifecycleError("batch state contains an invalid subrequest")
        request_id = item.get("request_id")
        if not isinstance(request_id, str) or request_id in seen:
            raise BatchLifecycleError("batch state contains duplicate request identity")
        seen.add(request_id)
        key = item.get("idempotency_key")
        repository = item.get("repository")
        if not isinstance(key, str) or key in seen_keys or not key.startswith(state["batch_id"] + ":"):
            raise BatchLifecycleError("batch state contains an invalid or duplicate idempotency key")
        seen_keys.add(key)
        if not isinstance(repository, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
            raise BatchLifecycleError("batch state contains an invalid target repository")
        if item.get("operation") != "rest.repository.metadata.get":
            raise BatchLifecycleError("batch state contains a non-read-only operation")
        if not isinstance(item.get("request_digest"), str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", item["request_digest"]):
            raise BatchLifecycleError("batch state contains an invalid request digest")
        if type(item.get("retry_safe")) is not bool or type(item.get("attempt")) is not int or item["attempt"] < 0:
            raise BatchLifecycleError("batch state retry or attempt metadata is invalid")
        if item["status"] == "leased":
            if not item.get("worker_id") or not item.get("lease_until") or not item.get("dispatch_run_id"):
                raise BatchLifecycleError("leased subrequest is missing exact lease identity")
            _utc(item["lease_until"])
        elif item.get("worker_id") or item.get("lease_until"):
            raise BatchLifecycleError("non-leased subrequest retains an active lease")
        if item["status"] in TERMINAL_STATUSES:
            if not isinstance(item.get("result_digest"), str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", item["result_digest"]):
                raise BatchLifecycleError("terminal subrequest lacks a canonical result digest")
        if item["status"] == "deferred":
            if item.get("retry_safe") is not True or not item.get("retry_at"):
                raise BatchLifecycleError("deferred subrequest lacks safe retry evidence")
            _utc(item["retry_at"])



def authorize_batch_dispatch(
    state: dict[str, Any],
    *,
    batch_digest: str,
    dispatch_key: str,
    now: str,
) -> dict[str, Any]:
    """Persist the exact dispatch intent before calling workflow_dispatch."""
    _validate_state(state)
    if batch_digest != state["manifest_digest"]:
        raise BatchLifecycleError("batch manifest digest changed before dispatch authorization")
    if state.get("status") != "pending" or state.get("dispatch_outcome") != "not_started":
        raise BatchLifecycleError("batch is not in a dispatchable state")
    if not isinstance(dispatch_key, str) or not dispatch_key.startswith(state["batch_id"] + ":") or len(dispatch_key) > 128:
        raise BatchLifecycleError("batch dispatch key is invalid")
    _utc(now)
    updated = deepcopy(state)
    updated.update(
        status="dispatching",
        dispatch_key=dispatch_key,
        dispatch_authorized_at=now,
        dispatch_attempt=int(state.get("dispatch_attempt", 0)) + 1,
        dispatch_outcome="authorized",
    )
    return updated


def correlate_batch_dispatch(
    state: dict[str, Any],
    *,
    batch_digest: str,
    dispatch_key: str,
    run_id: int,
    run_attempt: int,
) -> dict[str, Any]:
    """Correlate one exact workflow run to the previously persisted dispatch intent."""
    _validate_state(state)
    if batch_digest != state["manifest_digest"] or dispatch_key != state.get("dispatch_key"):
        raise BatchLifecycleError("workflow run does not match the authorized batch dispatch")
    if state.get("dispatch_outcome") not in {"authorized", "ambiguous"}:
        if state.get("dispatch_run_id") == str(run_id) and state.get("dispatch_run_attempt") == run_attempt:
            return deepcopy(state)
        raise BatchLifecycleError("batch dispatch is already correlated to another run")
    if type(run_id) is not int or run_id <= 0 or type(run_attempt) is not int or run_attempt <= 0:
        raise BatchLifecycleError("workflow run identity is invalid")
    updated = deepcopy(state)
    updated.update(
        status="running",
        dispatch_run_id=str(run_id),
        dispatch_run_attempt=run_attempt,
        dispatch_outcome="dispatched",
    )
    return updated


def mark_batch_dispatch_ambiguous(
    state: dict[str, Any],
    *,
    batch_digest: str,
    dispatch_key: str,
) -> dict[str, Any]:
    """Quarantine an uncertain dispatch; never authorize a blind second dispatch."""
    _validate_state(state)
    if batch_digest != state["manifest_digest"] or dispatch_key != state.get("dispatch_key"):
        raise BatchLifecycleError("ambiguous dispatch evidence does not match batch identity")
    if state.get("dispatch_outcome") not in {"authorized", "ambiguous"}:
        raise BatchLifecycleError("only an authorized dispatch can become ambiguous")
    updated = deepcopy(state)
    updated.update(status="manual_review", dispatch_outcome="ambiguous")
    return updated


def lease_target_group(
    state: dict[str, Any],
    *,
    batch_digest: str,
    dispatch_run_id: int,
    worker_id: str,
    repository: str,
    lease_until: str,
    now: str,
    dispatch_run_attempt: int = 1,
) -> dict[str, Any]:
    """Lease all currently pending subrequests for one exact target, serially."""
    _validate_state(state)
    if batch_digest != state["manifest_digest"]:
        raise BatchLifecycleError("batch manifest digest changed before worker lease")
    if type(dispatch_run_id) is not int or dispatch_run_id <= 0:
        raise BatchLifecycleError("dispatch_run_id must be a positive integer")
    if type(dispatch_run_attempt) is not int or dispatch_run_attempt <= 0:
        raise BatchLifecycleError("dispatch_run_attempt must be a positive integer")
    if not isinstance(worker_id, str) or not worker_id or len(worker_id) > 128:
        raise BatchLifecycleError("worker_id is invalid")
    now_dt, lease_dt = _utc(now), _utc(lease_until)
    if lease_dt <= now_dt:
        raise BatchLifecycleError("lease_until must be in the future")
    if state.get("dispatch_outcome") != "dispatched" or state.get("status") != "running":
        raise BatchLifecycleError("batch workflow run has not been exactly correlated")
    if state.get("dispatch_run_id") not in {"", str(dispatch_run_id)}:
        raise BatchLifecycleError("batch is already correlated to a different workflow run")
    if state.get("dispatch_run_attempt") not in {0, dispatch_run_attempt}:
        raise BatchLifecycleError("batch is already correlated to a different workflow run attempt")
    updated = deepcopy(state)
    selected = [
        item for item in updated["subrequests"]
        if item.get("repository", "").casefold() == repository.casefold()
        and item.get("status") == "pending"
    ]
    if not selected:
        raise BatchLifecycleError("target group has no pending subrequests to lease")
    if any(item.get("status") == "leased" and item.get("repository", "").casefold() == repository.casefold()
           for item in updated["subrequests"]):
        raise BatchLifecycleError("target already has an active lease in this batch")
    for item in selected:
        item.update(
            status="leased",
            attempt=int(item.get("attempt", 0)) + 1,
            worker_id=worker_id,
            lease_until=lease_until,
            dispatch_run_id=str(dispatch_run_id),
            dispatch_run_attempt=dispatch_run_attempt,
        )
    updated["dispatch_run_id"] = str(dispatch_run_id)
    updated["dispatch_run_attempt"] = dispatch_run_attempt
    updated["status"] = "running"
    return updated


def lease_all_target_groups(
    state: dict[str, Any],
    *,
    batch_digest: str,
    dispatch_run_id: int,
    dispatch_run_attempt: int,
    worker_prefix: str,
    lease_until: str,
    now: str,
) -> dict[str, Any]:
    """Atomically lease every distinct target group before starting the matrix."""
    _validate_state(state)
    if state.get("status") != "running" or state.get("dispatch_outcome") != "dispatched":
        raise BatchLifecycleError("batch workflow run has not been exactly correlated")
    if batch_digest != state["manifest_digest"]:
        raise BatchLifecycleError("batch manifest digest changed before target leasing")
    if str(dispatch_run_id) != state.get("dispatch_run_id") or dispatch_run_attempt != state.get("dispatch_run_attempt"):
        raise BatchLifecycleError("target leases do not match the exact workflow run attempt")
    if not isinstance(worker_prefix, str) or not worker_prefix or len(worker_prefix) > 24:
        raise BatchLifecycleError("target worker prefix is invalid")
    now_dt, lease_dt = _utc(now), _utc(lease_until)
    if lease_dt <= now_dt:
        raise BatchLifecycleError("lease_until must be in the future")
    if any(item.get("status") == "leased" for item in state["subrequests"]):
        raise BatchLifecycleError("batch already has active target leases")
    updated = deepcopy(state)
    pending = [item for item in updated["subrequests"] if item.get("status") == "pending"]
    if not pending:
        raise BatchLifecycleError("batch has no pending subrequests to lease")
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in pending:
        groups.setdefault(item["repository"].casefold(), []).append(item)
    for repository, items in groups.items():
        worker_id = f"{worker_prefix}:{repository}"
        if len(worker_id) > 128:
            raise BatchLifecycleError("derived target worker identity exceeds the size limit")
        for item in items:
            item.update(
                status="leased",
                attempt=int(item.get("attempt", 0)) + 1,
                worker_id=worker_id,
                lease_until=lease_until,
                dispatch_run_id=str(dispatch_run_id),
                dispatch_run_attempt=dispatch_run_attempt,
            )
    updated["lease_until"] = lease_until
    return updated


def record_subrequest_result(
    state: dict[str, Any],
    *,
    batch_digest: str,
    dispatch_run_id: int,
    request_id: str,
    worker_id: str,
    status: str,
    result: dict[str, Any],
    result_digest: str,
    completed_at: str,
    retry_at: str = "",
    dispatch_run_attempt: int = 1,
) -> dict[str, Any]:
    """Accept an immutable result only for the exact leased request/run/worker."""
    _validate_state(state)
    if batch_digest != state["manifest_digest"]:
        raise BatchLifecycleError("result batch digest does not match admitted manifest")
    if str(dispatch_run_id) != state.get("dispatch_run_id"):
        raise BatchLifecycleError("result belongs to a different workflow run")
    if dispatch_run_attempt != state.get("dispatch_run_attempt"):
        raise BatchLifecycleError("result belongs to a different workflow run attempt")
    if status not in TERMINAL_STATUSES:
        raise BatchLifecycleError("result status is not a recognized terminal outcome")
    if not isinstance(result, dict) or not isinstance(result_digest, str):
        raise BatchLifecycleError("result evidence or digest is invalid")
    expected_result_digest = "sha256:" + hashlib.sha256(_canonical(result)).hexdigest()
    if result_digest != expected_result_digest:
        raise BatchLifecycleError("result digest does not match canonical evidence")
    _utc(completed_at)
    if status == "deferred":
        if result.get("retry_safe") is not True:
            raise BatchLifecycleError("deferred result must prove retry_safe=true")
        if not retry_at:
            raise BatchLifecycleError("deferred result requires an explicit retry_at")
        _utc(retry_at)
    elif retry_at:
        raise BatchLifecycleError("retry_at is only valid for a deferred result")
    updated = deepcopy(state)
    matches = [item for item in updated["subrequests"] if item.get("request_id") == request_id]
    if len(matches) != 1:
        raise BatchLifecycleError("result request_id is not present exactly once in batch")
    item = matches[0]
    if item.get("status") in TERMINAL_STATUSES:
        if item.get("result_digest") == result_digest and item.get("status") == status:
            return updated
        raise BatchLifecycleError("conflicting result for an already terminal subrequest")
    if item.get("status") != "leased" or item.get("worker_id") != worker_id:
        raise BatchLifecycleError("result does not match the active subrequest lease")
    if item.get("dispatch_run_id") != str(dispatch_run_id):
        raise BatchLifecycleError("result does not match the subrequest dispatch run")
    if item.get("dispatch_run_attempt") != dispatch_run_attempt:
        raise BatchLifecycleError("result does not match the subrequest dispatch run attempt")
    item.update(
        status=status,
        retry_safe=(status == "deferred" and result.get("retry_safe") is True),
        result_digest=result_digest,
        completed_at=completed_at,
        retry_at=retry_at,
        lease_until="",
        result_worker_id=worker_id,
        worker_id="",
    )
    if any(entry.get("status") == "unresolved" for entry in updated["subrequests"]):
        updated["status"] = "manual_review"
    elif all(entry.get("status") in TERMINAL_STATUSES for entry in updated["subrequests"]):
        updated["status"] = "completed"
    return updated


def mark_unleased_subrequest_unresolved(
    state: dict[str, Any],
    *,
    batch_digest: str,
    dispatch_run_id: int,
    dispatch_run_attempt: int,
    request_id: str,
    reason_code: str,
    completed_at: str,
) -> dict[str, Any]:
    """Quarantine a pending request when its exact Apply run failed before leasing it."""
    _validate_state(state)
    if batch_digest != state["manifest_digest"]:
        raise BatchLifecycleError("unleased unresolved evidence does not match batch manifest")
    if (
        state.get("status") not in {"running", "manual_review"}
        or state.get("dispatch_outcome") != "dispatched"
        or state.get("dispatch_run_id") != str(dispatch_run_id)
        or state.get("dispatch_run_attempt") != dispatch_run_attempt
    ):
        raise BatchLifecycleError("unleased unresolved evidence belongs to a different workflow run")
    if not isinstance(reason_code, str) or not reason_code or len(reason_code) > 64:
        raise BatchLifecycleError("unleased unresolved reason code is invalid")
    _utc(completed_at)
    updated = deepcopy(state)
    matches = [item for item in updated["subrequests"] if item.get("request_id") == request_id]
    if len(matches) != 1:
        raise BatchLifecycleError("unleased unresolved request identity is not present exactly once")
    item = matches[0]
    if item.get("status") != "pending":
        raise BatchLifecycleError("only a pending subrequest can be marked unleased unresolved")
    evidence = {
        "request_id": request_id,
        "request_digest": item["request_digest"],
        "status": "unresolved",
        "error_code": reason_code,
    }
    item.update(
        status="unresolved",
        retry_safe=False,
        retry_at="",
        lease_until="",
        worker_id="",
        result_digest="sha256:" + hashlib.sha256(_canonical(evidence)).hexdigest(),
        completed_at=completed_at,
        error_code=reason_code,
    )
    updated["status"] = "manual_review"
    return updated


def mark_subrequest_unresolved(
    state: dict[str, Any],
    *,
    batch_digest: str,
    dispatch_run_id: int,
    dispatch_run_attempt: int,
    request_id: str,
    expected_worker_id: str,
    reason_code: str,
) -> dict[str, Any]:
    """Quarantine a leased request when a terminal workflow has no verifiable artifact."""
    _validate_state(state)
    if batch_digest != state["manifest_digest"]:
        raise BatchLifecycleError("unresolved evidence does not match batch manifest")
    if str(dispatch_run_id) != state.get("dispatch_run_id") or dispatch_run_attempt != state.get("dispatch_run_attempt"):
        raise BatchLifecycleError("unresolved evidence belongs to a different workflow run attempt")
    if not isinstance(reason_code, str) or not reason_code or len(reason_code) > 64:
        raise BatchLifecycleError("unresolved reason code is invalid")
    updated = deepcopy(state)
    matches = [item for item in updated["subrequests"] if item.get("request_id") == request_id]
    if len(matches) != 1:
        raise BatchLifecycleError("unresolved request identity is not present exactly once")
    item = matches[0]
    if item.get("status") in TERMINAL_STATUSES:
        if item.get("status") == "unresolved":
            return updated
        raise BatchLifecycleError("cannot replace an existing terminal subrequest result")
    if item.get("status") != "leased" or item.get("worker_id") != expected_worker_id:
        raise BatchLifecycleError("unresolved evidence does not match the active target lease")
    if item.get("dispatch_run_id") != str(dispatch_run_id) or item.get("dispatch_run_attempt") != dispatch_run_attempt:
        raise BatchLifecycleError("unresolved evidence does not match the target lease run")
    evidence = {
        "request_id": request_id,
        "request_digest": item["request_digest"],
        "status": "unresolved",
        "error_code": reason_code,
        "worker_id": expected_worker_id,
    }
    item.update(
        status="unresolved",
        retry_safe=False,
        retry_at="",
        lease_until="",
        worker_id="",
        result_digest="sha256:" + hashlib.sha256(_canonical(evidence)).hexdigest(),
        error_code=reason_code,
        result_worker_id=expected_worker_id,
    )
    updated["status"] = "manual_review"
    return updated


def expire_subrequest_lease(
    state: dict[str, Any],
    *,
    request_id: str,
    expected_worker_id: str,
    expected_dispatch_run_id: int,
    expected_dispatch_run_attempt: int,
    now: str,
) -> dict[str, Any]:
    """Expired leases become unresolved, never pending: expiry is not proof of no work."""
    _validate_state(state)
    now_dt = _utc(now)
    updated = deepcopy(state)
    matches = [item for item in updated["subrequests"] if item.get("request_id") == request_id]
    if len(matches) != 1:
        raise BatchLifecycleError("request_id is not present exactly once in batch")
    item = matches[0]
    if item.get("status") != "leased" or item.get("worker_id") != expected_worker_id:
        raise BatchLifecycleError("lease identity changed before expiry reconciliation")
    if item.get("dispatch_run_id") != str(expected_dispatch_run_id):
        raise BatchLifecycleError("lease belongs to a different workflow run")
    if item.get("dispatch_run_attempt") != expected_dispatch_run_attempt:
        raise BatchLifecycleError("lease belongs to a different workflow run attempt")
    if not item.get("lease_until") or _utc(item["lease_until"]) > now_dt:
        raise BatchLifecycleError("subrequest lease has not expired")
    evidence = {
        "request_id": request_id,
        "request_digest": item["request_digest"],
        "status": "unresolved",
        "error_code": "LEASE_EXPIRED_WITHOUT_VERIFIED_RESULT",
        "worker_id": expected_worker_id,
    }
    item.update(
        status="unresolved",
        retry_safe=False,
        retry_at="",
        lease_until="",
        worker_id="",
        result_digest="sha256:" + hashlib.sha256(_canonical(evidence)).hexdigest(),
        error_code="LEASE_EXPIRED_WITHOUT_VERIFIED_RESULT",
        result_worker_id=expected_worker_id,
        completed_at=now,
    )
    updated["status"] = "manual_review"
    return updated


def batch_finalization_digest(state: dict[str, Any]) -> str:
    """Return a stable digest only when every subrequest has a terminal outcome."""
    _validate_state(state)
    if any(item.get("status") not in TERMINAL_STATUSES for item in state["subrequests"]):
        raise BatchLifecycleError("batch cannot finalize while subrequests remain pending or leased")
    outcomes = [
        {
            "request_id": item["request_id"],
            "request_digest": item["request_digest"],
            "status": item["status"],
            "result_digest": item.get("result_digest", ""),
            "error_code": item.get("error_code", ""),
            "retry_safe": item.get("retry_safe", False),
            "result_worker_id": item.get("result_worker_id", ""),
        }
        for item in sorted(state["subrequests"], key=lambda entry: entry["request_id"])
    ]
    return "sha256:" + hashlib.sha256(_canonical({
        "batch_id": state["batch_id"],
        "manifest_digest": state["manifest_digest"],
        "dispatch_run_id": state.get("dispatch_run_id", ""),
        "dispatch_run_attempt": state.get("dispatch_run_attempt", 0),
        "outcomes": outcomes,
    })).hexdigest()


def render_batch_state(state: dict[str, Any]) -> str:
    """Serialize a validated state marker, compressing large state without relaxing the comment bound."""
    _validate_state(state)
    raw = _canonical(state)
    if len(raw) >= STATE_COMPRESSION_THRESHOLD_BYTES:
        encoded = base64.b64encode(zlib.compress(raw, level=9)).decode("ascii")
        body = BATCH_STATE_MARKER + "\n" + STATE_COMPRESSION_HEADER + "\n" + encoded
    else:
        body = BATCH_STATE_MARKER + "\n" + raw.decode("utf-8")
    if len(body.encode("utf-8")) > 60_000:
        raise BatchLifecycleError("batch state marker exceeds the 60 KB Issue comment budget")
    return body


def parse_batch_state(body: str) -> dict[str, Any]:
    """Parse one exact state marker, supporting legacy JSON and bounded compressed JSON."""
    if not isinstance(body, str) or len(body.encode("utf-8")) > 60_000:
        raise BatchLifecycleError("batch state marker must be text no larger than 60 KB")
    lines = body.splitlines()
    if not lines or lines[0] != BATCH_STATE_MARKER:
        raise BatchLifecycleError("missing exact batch state marker")
    payload_lines = lines[1:]
    if payload_lines and payload_lines[0].startswith("encoding:"):
        if payload_lines[0] != STATE_COMPRESSION_HEADER:
            raise BatchLifecycleError("batch state marker uses an unsupported encoding")
        encoded = "".join(payload_lines[1:]).strip()
        try:
            compressed = base64.b64decode(encoded.encode("ascii"), validate=True)
            decoder = zlib.decompressobj()
            raw = decoder.decompress(compressed, MAX_BATCH_STATE_UNCOMPRESSED_BYTES + 1)
            if (
                len(raw) > MAX_BATCH_STATE_UNCOMPRESSED_BYTES
                or decoder.unconsumed_tail
                or not decoder.eof
                or decoder.unused_data
            ):
                raise BatchLifecycleError("compressed batch state exceeds its bounded payload")
            payload = raw.decode("utf-8")
        except BatchLifecycleError:
            raise
        except (binascii.Error, UnicodeError, ValueError, zlib.error) as exc:
            raise BatchLifecycleError("batch state marker contains invalid compressed JSON") from exc
    else:
        payload = "\n".join(payload_lines).strip()
    try:
        state = strict_json_loads(payload)
    except (TaskError, TypeError, ValueError) as exc:
        raise BatchLifecycleError("batch state marker contains invalid or duplicate-key JSON") from exc
    _validate_state(state)
    return state


def resume_deferred_batch(
    state: dict[str, Any],
    *,
    expected_manifest_digest: str,
    previous_run_id: int,
    previous_run_conclusion: str,
    now: str,
) -> dict[str, Any]:
    """Start a new exact run only for due deferred subrequests after prior-run reconciliation.

    The caller must obtain the conclusion from the exact correlated workflow run. Failed,
    cancelled, unresolved, or expired-lease outcomes are never implicitly replayed.
    """
    _validate_state(state)
    if expected_manifest_digest != state["manifest_digest"]:
        raise BatchLifecycleError("batch manifest digest changed before recovery")
    if str(previous_run_id) != state.get("dispatch_run_id") or state.get("dispatch_outcome") != "dispatched":
        raise BatchLifecycleError("previous run identity does not match batch state")
    if previous_run_conclusion not in {"success", "failure", "cancelled", "timed_out"}:
        raise BatchLifecycleError("previous workflow run is not conclusively terminal")
    now_dt = _utc(now)
    updated = deepcopy(state)
    if any(item.get("status") == "leased" for item in updated["subrequests"]):
        raise BatchLifecycleError("active subrequest leases must be reconciled before recovery")
    if any(item.get("status") == "unresolved" for item in updated["subrequests"]):
        raise BatchLifecycleError("unresolved subrequests require exact manual reconciliation")
    due = [
        item for item in updated["subrequests"]
        if item.get("status") == "deferred"
        and item.get("retry_safe") is True
        and item.get("retry_at")
        and _utc(item["retry_at"]) <= now_dt
    ]
    if not due:
        raise BatchLifecycleError("no safely deferred subrequests are due for recovery")
    for item in due:
        item.update(status="pending", retry_safe=False, retry_at="", lease_until="", worker_id="", result_digest="", result_worker_id="", error_code="", dispatch_run_id="", dispatch_run_attempt=0)
        item.pop("completed_at", None)
    updated["dispatch_key"] = ""
    updated["dispatch_authorized_at"] = ""
    updated["dispatch_outcome"] = "not_started"
    updated["dispatch_run_id"] = ""
    updated["dispatch_run_attempt"] = 0
    updated["status"] = "pending"
    updated["lease_until"] = ""
    return updated


def finalize_batch_state(state: dict[str, Any], *, finalized_at: str) -> dict[str, Any]:
    """Freeze a complete outcome digest after all subrequests reach terminal states."""
    _validate_state(state)
    _utc(finalized_at)
    if state.get("finalized_at"):
        expected = batch_finalization_digest(state)
        if state.get("final_result_digest") != expected:
            raise BatchLifecycleError("existing finalization digest does not match batch outcomes")
        return deepcopy(state)
    digest = batch_finalization_digest(state)
    updated = deepcopy(state)
    updated.update(
        status=("manual_review" if any(item.get("status") == "unresolved" for item in state["subrequests"]) else "completed"),
        finalized_at=finalized_at,
        final_result_digest=digest,
        lease_until="",
    )
    return updated
