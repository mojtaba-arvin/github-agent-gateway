"""Typed, fail-closed classification for Gateway manual reconciliation."""
from __future__ import annotations

from enum import Enum
from typing import Any, Mapping


class ReconciliationReason(str, Enum):
    SOURCE_ADMISSION_IDENTITY_MISMATCH = "SOURCE_ADMISSION_IDENTITY_MISMATCH"
    REACHABLE_PARTIAL_WRITE = "REACHABLE_PARTIAL_WRITE"
    NO_REACHABLE_CHANGE = "NO_REACHABLE_CHANGE"
    UNKNOWN_MUTATION_OUTCOME = "UNKNOWN_MUTATION_OUTCOME"


REQUIRED_EVIDENCE: dict[ReconciliationReason, tuple[str, ...]] = {
    ReconciliationReason.SOURCE_ADMISSION_IDENTITY_MISMATCH: (
        "request_id", "request_digest", "failure_code", "expected_observed_identity",
    ),
    ReconciliationReason.REACHABLE_PARTIAL_WRITE: (
        "request_id", "request_digest", "mutation_evidence", "target_state_readback",
    ),
    ReconciliationReason.NO_REACHABLE_CHANGE: (
        "request_id", "request_digest", "mutation_evidence", "proof_no_reachable_write",
    ),
    ReconciliationReason.UNKNOWN_MUTATION_OUTCOME: (
        "request_id", "request_digest", "mutation_evidence", "semantic_postcondition_readback",
    ),
}

_IDENTITY_MISMATCH_CODES = frozenset({
    "REQUEST_IDENTITY_MISMATCH",
    "SOURCE_IDENTITY_MISMATCH",
    "ADMISSION_IDENTITY_MISMATCH",
    "REQUEST_ID_MISMATCH",
    "REQUEST_DIGEST_MISMATCH",
    "TARGET_REPOSITORY_MISMATCH",
    "GATEWAY_SHA_MISMATCH",
    "ACTOR_IDENTITY_MISMATCH",
})

_REACHABLE_WRITE_SEGMENTS = frozenset({
    "refs", "trees", "commits", "pulls", "issues", "releases", "contents",
})


def _payload(record: Mapping[str, Any]) -> dict[str, Any]:
    value = record.get("terminal_result_payload")
    if not isinstance(value, dict):
        value = record.get("payload")
    return value if isinstance(value, dict) else {}


def _mutation_evidence(record: Mapping[str, Any], payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    value = payload.get("mutation_evidence")
    if not isinstance(value, list):
        value = record.get("mutation_evidence")
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _path_segments(item: Mapping[str, Any]) -> tuple[str, ...]:
    path = item.get("path")
    if not isinstance(path, str):
        return ()
    return tuple(part.casefold() for part in path.strip("/").split("/") if part)


def _accepted(item: Mapping[str, Any]) -> bool:
    return item.get("accepted") is True or item.get("outcome") in {
        "accepted", "accepted_unreadable", "in_flight",
        "unconfirmed_graphql_errors", "unconfirmed_transport_error",
        "unconfirmed_upstream_error",
    }


def _definitely_rejected(item: Mapping[str, Any]) -> bool:
    return item.get("accepted") is False and item.get("outcome") == "rejected"


def _is_blob_only(item: Mapping[str, Any]) -> bool:
    segments = _path_segments(item)
    return (
        len(segments) >= 5
        and segments[0] == "repos"
        and segments[3:5] == ("git", "blobs")
    )


def _is_reachable_write(item: Mapping[str, Any]) -> bool:
    segments = _path_segments(item)
    if not segments:
        return False
    if _is_blob_only(item):
        return False
    return any(segment in _REACHABLE_WRITE_SEGMENTS for segment in segments)


def classify_reconciliation_reason(record: Mapping[str, Any]) -> ReconciliationReason:
    """Classify a manual-review record without inferring success from transport acceptance."""
    if not isinstance(record, Mapping):
        return ReconciliationReason.UNKNOWN_MUTATION_OUTCOME

    payload = _payload(record)
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    failure_code = record.get("failure_code") or payload.get("failure_code")
    if not isinstance(failure_code, str):
        failure_code = data.get("error_code") or data.get("error_category")
    if isinstance(failure_code, str) and failure_code in _IDENTITY_MISMATCH_CODES:
        return ReconciliationReason.SOURCE_ADMISSION_IDENTITY_MISMATCH

    evidence = _mutation_evidence(record, payload)
    accepted = [item for item in evidence if _accepted(item)]
    unknown = [
        item for item in evidence
        if not _accepted(item) and not _definitely_rejected(item)
    ]
    status = str(payload.get("status") or record.get("status") or "").casefold()
    adoption_status = str(data.get("adoption_status") or "").casefold()

    if evidence and (status == "partial" or adoption_status == "partial"):
        if any(_is_reachable_write(item) for item in accepted):
            return ReconciliationReason.REACHABLE_PARTIAL_WRITE
        if not unknown and all(
            _definitely_rejected(item) or (_accepted(item) and _is_blob_only(item))
            for item in evidence
        ):
            return ReconciliationReason.NO_REACHABLE_CHANGE

    return ReconciliationReason.UNKNOWN_MUTATION_OUTCOME


def reconciliation_reason_metadata(record: Mapping[str, Any]) -> dict[str, Any]:
    """Return a bounded reason/evidence contract without copying raw mutation data."""
    reason = classify_reconciliation_reason(record)
    payload = _payload(record)
    evidence = _mutation_evidence(record, payload)
    request_id = record.get("request_id") or payload.get("request_id")
    request_digest = record.get("request_digest") or payload.get("request_digest")
    failure_code = record.get("failure_code") or payload.get("failure_code")
    if not isinstance(failure_code, str):
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        failure_code = data.get("error_code") or data.get("error_category")
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    reconciliation = data.get("reconciliation") if isinstance(data.get("reconciliation"), dict) else {}
    identity_details = record.get("identity_mismatch") or payload.get("identity_mismatch") or data.get("identity_mismatch")
    present = {
        "request_id": isinstance(request_id, str) and bool(request_id.strip()),
        "request_digest": isinstance(request_digest, str) and len(request_digest) == 64,
        "failure_code": isinstance(failure_code, str) and bool(failure_code.strip()),
        "expected_observed_identity": isinstance(identity_details, dict) and bool(identity_details),
        "mutation_evidence": bool(evidence),
        "target_state_readback": any(bool(item.get("readbacks")) for item in evidence),
        "semantic_postcondition_readback": (
            payload.get("semantic_postcondition_verified") is True
            or data.get("semantic_postcondition_verified") is True
            or reconciliation.get("semantic_postcondition_verified") is True
        ),
        "proof_no_reachable_write": bool(evidence) and all(
            _definitely_rejected(item) or (_accepted(item) and _is_blob_only(item))
            for item in evidence
        ),
    }
    required = REQUIRED_EVIDENCE[reason]
    return {
        "reason_code": reason.value,
        "required_evidence": list(required),
        "evidence_missing": [field for field in required if not present.get(field, False)],
    }
