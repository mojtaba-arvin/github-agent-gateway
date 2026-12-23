"""Typed, evidence-bound reconciliation cases for Gateway request lifecycles."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class ReconciliationReason(str, Enum):
    UNKNOWN_MUTATION_OUTCOME = "unknown_mutation_outcome"
    REACHABLE_PARTIAL_WRITE = "reachable_partial_write"
    SOURCE_IDENTITY_MISMATCH = "source_identity_mismatch"
    REQUEST_IDENTITY_MISMATCH = "request_identity_mismatch"
    DUPLICATE_POSSIBLE_EXECUTION = "duplicate_possible_execution"
    TARGET_RUN_UNCORRELATED = "target_run_uncorrelated"
    INVALID_REQUEST_CONTRACT = "invalid_request_contract"
    AUTHORIZATION_INVALID = "authorization_invalid"
    QUEUE_LEASE_UNRESOLVED = "queue_lease_unresolved"
    MAX_RETRIES_EXCEEDED = "max_retries_exceeded"
    OPERATIONAL_STATE_UNCERTAIN = "operational_state_uncertain"


_CODE_TO_REASON = {
    "RESULT_UNCONFIRMED": ReconciliationReason.UNKNOWN_MUTATION_OUTCOME,
    "UNKNOWN_MUTATION_OUTCOME": ReconciliationReason.UNKNOWN_MUTATION_OUTCOME,
    "UNCONFIRMED_MUTATION": ReconciliationReason.UNKNOWN_MUTATION_OUTCOME,
    "PARTIAL": ReconciliationReason.REACHABLE_PARTIAL_WRITE,
    "PARTIAL_RESULT": ReconciliationReason.REACHABLE_PARTIAL_WRITE,
    "REACHABLE_PARTIAL_WRITE": ReconciliationReason.REACHABLE_PARTIAL_WRITE,
    "SOURCE_IDENTITY_MISMATCH": ReconciliationReason.SOURCE_IDENTITY_MISMATCH,
    "REQUEST_IDENTITY_MISMATCH": ReconciliationReason.REQUEST_IDENTITY_MISMATCH,
    "DUPLICATE_WITH_POSSIBLE_EXECUTION": ReconciliationReason.DUPLICATE_POSSIBLE_EXECUTION,
    "DUPLICATE_POSSIBLE_EXECUTION": ReconciliationReason.DUPLICATE_POSSIBLE_EXECUTION,
    "TARGET_RUN_UNCORRELATED": ReconciliationReason.TARGET_RUN_UNCORRELATED,
    "TARGET_STATE_UNVERIFIED": ReconciliationReason.TARGET_RUN_UNCORRELATED,
    "INVALID_REQUEST_CONTRACT": ReconciliationReason.INVALID_REQUEST_CONTRACT,
    "MALFORMED_QUEUE_MARKER": ReconciliationReason.INVALID_REQUEST_CONTRACT,
    "INVALID_RETRY_TIMESTAMP": ReconciliationReason.INVALID_REQUEST_CONTRACT,
    "QUEUE_MARKER_HISTORY_CONFLICT": ReconciliationReason.REQUEST_IDENTITY_MISMATCH,
    "BATCH_AUTHORIZATION_INVALID": ReconciliationReason.AUTHORIZATION_INVALID,
    "AUTHORIZATION_INVALID": ReconciliationReason.AUTHORIZATION_INVALID,
    "QUEUE_LEASE_UNRESOLVED": ReconciliationReason.QUEUE_LEASE_UNRESOLVED,
    "MAX_RETRIES_EXCEEDED": ReconciliationReason.MAX_RETRIES_EXCEEDED,
}

_REQUIRED_EVIDENCE: dict[ReconciliationReason, tuple[str, ...]] = {
    ReconciliationReason.UNKNOWN_MUTATION_OUTCOME: ("request_id", "request_digest", "repository", "workflow_run", "mutation_count", "mutation_evidence_sha256"),
    ReconciliationReason.REACHABLE_PARTIAL_WRITE: ("request_id", "request_digest", "repository", "workflow_run", "mutation_count", "mutation_evidence_sha256"),
    ReconciliationReason.SOURCE_IDENTITY_MISMATCH: ("source_issue_number", "expected_actor_id", "observed_actor_id", "request_digest"),
    ReconciliationReason.REQUEST_IDENTITY_MISMATCH: ("request_id", "request_digest", "repository", "mismatch_fields"),
    ReconciliationReason.DUPLICATE_POSSIBLE_EXECUTION: ("request_id", "request_digest", "repository", "duplicate_issue_number"),
    ReconciliationReason.TARGET_RUN_UNCORRELATED: ("request_id", "request_digest", "repository", "workflow_run"),
    ReconciliationReason.INVALID_REQUEST_CONTRACT: ("source_issue_number", "request_digest", "failure_code"),
    ReconciliationReason.AUTHORIZATION_INVALID: ("source_issue_number", "request_digest", "failure_code"),
    ReconciliationReason.QUEUE_LEASE_UNRESOLVED: ("request_id", "request_digest", "queue_run_id", "lease_until"),
    ReconciliationReason.MAX_RETRIES_EXCEEDED: ("request_id", "request_digest", "queue_attempt"),
    ReconciliationReason.OPERATIONAL_STATE_UNCERTAIN: ("source_issue_number", "request_id", "request_digest", "failure_code"),
}

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def classify_reconciliation_reason(code: object, record: dict[str, Any] | None = None) -> ReconciliationReason:
    """Map external failure labels to a closed reason taxonomy."""
    if isinstance(code, str) and code in _CODE_TO_REASON:
        return _CODE_TO_REASON[code]
    if isinstance(record, dict):
        status = str(record.get("terminal_status") or record.get("status") or "").upper()
        if status in {"RESULT_UNCONFIRMED", "UNCONFIRMED"}:
            return ReconciliationReason.UNKNOWN_MUTATION_OUTCOME
        if status in {"PARTIAL", "DISPATCHED_UNMATCHED", "ALREADY_DISPATCHED"}:
            return ReconciliationReason.REACHABLE_PARTIAL_WRITE
    return ReconciliationReason.OPERATIONAL_STATE_UNCERTAIN


def _canonical_digest(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_reconciliation_case(
    repository: str,
    issue: dict[str, Any],
    record: dict[str, Any],
    observed_at: str | None = None,
) -> dict[str, Any]:
    """Build a stable case from immutable request identity and typed evidence."""
    issue_number = issue.get("number")
    if type(issue_number) is not int or issue_number <= 0:
        raise ValueError("reconciliation source Issue number is invalid")
    request_id = str(record.get("request_id") or f"issue-{issue_number}")[:128]
    request_digest = str(record.get("request_digest") or "")
    reason_code = classify_reconciliation_reason(
        record.get("reconciliation_failure_code") or record.get("failure_code") or record.get("terminal_status"),
        record,
    )
    user = issue.get("user") if isinstance(issue.get("user"), dict) else {}
    terminal_payload = record.get("terminal_result_payload")
    if not isinstance(terminal_payload, dict):
        terminal_payload = {}
    mutation_evidence = terminal_payload.get("mutation_evidence")
    if not isinstance(mutation_evidence, list):
        mutation_evidence = record.get("mutation_evidence")
    if not isinstance(mutation_evidence, list):
        mutation_evidence = []
    evidence: dict[str, Any] = {
        "source_issue_number": issue_number,
        "request_id": request_id,
        "request_digest": request_digest,
        "repository": str(record.get("repository") or repository),
        "operation": str(record.get("operation") or ""),
        "failure_code": str(record.get("reconciliation_failure_code") or record.get("failure_code") or record.get("terminal_status") or ""),
        "expected_actor_id": str(record.get("actor_id") or ""),
        "observed_actor_id": str(user.get("id") or ""),
        "mismatch_fields": record.get("identity_mismatch_fields") or record.get("mismatch_fields") or [],
        "duplicate_issue_number": record.get("duplicate_issue_number"),
        "workflow_run": str(record.get("terminal_result_run") or record.get("queue_run_url") or record.get("workflow_run") or ""),
        "queue_run_id": str(record.get("queue_run_id") or ""),
        "lease_until": str(record.get("lease_until") or ""),
        "queue_attempt": record.get("attempt"),
        "mutation_count": len(mutation_evidence),
        "mutation_evidence_sha256": str(record.get("mutation_evidence_sha256") or terminal_payload.get("mutation_evidence_sha256") or ""),
        "target_workflow_run": str(record.get("target_workflow_run") or ""),
    }
    missing = [field for field in _REQUIRED_EVIDENCE[reason_code] if evidence.get(field) in (None, "", [])]
    # Do not silently downgrade an incomplete case to a different reason. Preserve
    # the original typed reason and make missing evidence explicit for the owner.
    evidence_digest = _canonical_digest(evidence)
    case_id = hashlib.sha256(
        f"{repository.casefold()}\n{issue_number}\n{request_id}\n{request_digest}\n{reason_code.value}".encode("utf-8")
    ).hexdigest()[:32]
    timestamp = observed_at or record.get("reconciliation_created_at") or datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    return {
        "schema_version": 1,
        "case_id": case_id,
        "reason_code": reason_code.value,
        "source_issue_number": issue_number,
        "request_id": request_id,
        "request_digest": request_digest,
        "repository": repository,
        "operation": evidence["operation"],
        "evidence": evidence,
        "evidence_sha256": evidence_digest,
        "evidence_complete": not missing,
        "missing_evidence": missing,
        "created_at": str(timestamp),
        "owner": str(record.get("reconciliation_owner") or repository.split("/", 1)[0]),
        "due_at": str(record.get("reconciliation_due_at") or ""),
        "policy": "bounded read-only diagnosis only; never replay an ambiguous mutation",
    }


NO_REACHABLE_CHANGE_VERIFIERS: dict[tuple[str, str], frozenset[str]] = {
    # GH-021 is the only verifier with a trusted producer in the executor today.
    # Do not register REST or workflow-dispatch contracts until their read-back
    # producers are implemented and independently bind the journal evidence.
    ("GH-021", "bootstrap.adoption"): frozenset({"gh021-blob-only-v1"}),
}


def is_verified_no_reachable_change(capability_id: object, operation: object, data: object) -> bool:
    """Accept only a proof from a verifier registered for this capability and operation."""
    if not isinstance(capability_id, str) or not isinstance(operation, str) or not isinstance(data, dict):
        return False
    proof = data.get("reconciliation")
    if not isinstance(proof, dict):
        return False
    verifier_id = proof.get("verifier_id")
    allowed = NO_REACHABLE_CHANGE_VERIFIERS.get((capability_id, operation))
    evidence_sha = proof.get("evidence_sha256")
    target_sha = proof.get("target_state_sha256")
    return bool(
        allowed
        and verifier_id in allowed
        and proof.get("verified") is True
        and proof.get("no_reachable_change") is True
        and proof.get("automatic_replay_allowed") is False
        and type(proof.get("reachable_mutations")) is int
        and proof.get("reachable_mutations") == 0
        and type(proof.get("readback_count")) is int
        and proof.get("readback_count") >= 1
        and isinstance(evidence_sha, str)
        and SHA256_RE.fullmatch(evidence_sha)
        and isinstance(target_sha, str)
        and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", target_sha)
    )


def reconciliation_comment_marker(case_id: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{32}", case_id):
        raise ValueError("reconciliation case ID is invalid")
    return f"<!-- gateway-reconciliation-case:{case_id} -->"


def record_reconciliation_case_metrics(
    metrics: dict[str, Any], case: dict[str, Any], *, created: bool, duplicate_suppressed: bool = False
) -> None:
    """Update per-run counters without double-counting an already indexed case."""
    if created:
        metrics["reconciliation_cases_created"] = int(metrics.get("reconciliation_cases_created", 0)) + 1
        counts = metrics.setdefault("reconciliation_cases_by_reason", {})
        code = str(case.get("reason_code") or "operational_state_uncertain")
        counts[code] = int(counts.get(code, 0)) + 1
        metrics["reconciliation_owner_notifications"] = int(metrics.get("reconciliation_owner_notifications", 0)) + 1
    if duplicate_suppressed:
        metrics["reconciliation_duplicate_events_suppressed"] = int(
            metrics.get("reconciliation_duplicate_events_suppressed", 0)
        ) + 1


def record_reconciliation_resolution_metrics(
    metrics: dict[str, Any], reason_code: str, outcome: str, *, false_positive: bool = False
) -> None:
    outcomes = metrics.setdefault("reconciliation_resolutions_by_outcome", {})
    outcomes[outcome] = int(outcomes.get(outcome, 0)) + 1
    reasons = metrics.setdefault("reconciliation_resolutions_by_reason", {})
    reasons[reason_code] = int(reasons.get(reason_code, 0)) + 1
    metrics["reconciliation_false_positive_count"] = int(metrics.get("reconciliation_false_positive_count", 0)) + int(false_positive)


__all__ = [
    "ReconciliationReason",
    "build_reconciliation_case",
    "classify_reconciliation_reason",
    "reconciliation_comment_marker",
    "record_reconciliation_case_metrics",
    "record_reconciliation_resolution_metrics",
    "is_verified_no_reachable_change",
]
