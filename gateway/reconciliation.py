"""Typed, bounded, read-only reconciliation policy for Gateway request outcomes."""
from __future__ import annotations

import hashlib
import json
import re
import urllib.parse
from datetime import datetime, timezone, timedelta
from enum import Enum
from typing import Any, Callable

from .api_contract import release_workflow_idempotency_key


RECONCILIATION_MARKER = "gateway-reconciliation:v1"
TRUSTED_RECONCILIATION_AUTHORS = {
    "github-actions[bot]",
    "mojtaba-repository-automation[bot]",
}


class ReasonCode(str, Enum):
    REQUEST_IDENTITY_MISMATCH = "REQUEST_IDENTITY_MISMATCH"
    REACHABLE_PARTIAL_WRITE = "REACHABLE_PARTIAL_WRITE"
    UNKNOWN_MUTATION_OUTCOME = "UNKNOWN_MUTATION_OUTCOME"
    READBACK_UNAVAILABLE = "READBACK_UNAVAILABLE"
    SEMANTIC_READBACK_UNVERIFIED = "SEMANTIC_READBACK_UNVERIFIED"
    BLOB_ONLY_NO_REACHABLE_CANDIDATE = "BLOB_ONLY_NO_REACHABLE_CANDIDATE"
    UNMATCHED_WORKFLOW_DISPATCH = "UNMATCHED_WORKFLOW_DISPATCH"
    CONFLICTING_TERMINAL_RESULTS = "CONFLICTING_TERMINAL_RESULTS"
    NO_REACHABLE_CHANGE = "NO_REACHABLE_CHANGE"
    SEMANTIC_POSTCONDITION_VERIFIED = "SEMANTIC_POSTCONDITION_VERIFIED"
    DISPATCH_CONFIRMED = "DISPATCH_CONFIRMED"
    RELEASE_WORKFLOW_SAFE_TO_RETRY = "RELEASE_WORKFLOW_SAFE_TO_RETRY"


REASON_REQUIRED_EVIDENCE: dict[str, tuple[str, ...]] = {
    ReasonCode.REQUEST_IDENTITY_MISMATCH.value: (
        "request_id", "request_digest", "repository", "mismatch_fields",
        "queue_attempt", "apply_dispatch_absent",
    ),
    ReasonCode.REACHABLE_PARTIAL_WRITE.value: (
        "request_id", "request_digest", "repository", "operation",
        "workflow_run", "mutation_count", "mutation_evidence_sha256",
    ),
    ReasonCode.UNKNOWN_MUTATION_OUTCOME.value: (
        "request_id", "request_digest", "repository", "operation",
        "workflow_run", "mutation_count", "mutation_evidence_sha256",
    ),
    ReasonCode.READBACK_UNAVAILABLE.value: (
        "request_id", "request_digest", "repository", "operation",
        "mutation_evidence_sha256", "readback_path",
    ),
    ReasonCode.SEMANTIC_READBACK_UNVERIFIED.value: (
        "request_id", "request_digest", "repository", "operation",
        "mutation_evidence_sha256", "readback_path",
    ),
    ReasonCode.BLOB_ONLY_NO_REACHABLE_CANDIDATE.value: (
        "request_id", "request_digest", "repository", "destination_base_sha",
        "mutation_evidence_sha256", "default_branch_readback",
    ),
    ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value: (
        "request_id", "request_digest", "repository", "operation",
        "workflow_run", "exact_run_inventory",
    ),
    ReasonCode.CONFLICTING_TERMINAL_RESULTS.value: (
        "request_id", "request_digest", "repository", "terminal_result_comment_ids",
    ),
    ReasonCode.NO_REACHABLE_CHANGE.value: (
        "request_id", "request_digest", "repository", "operation",
        "read_only_observation",
    ),
    ReasonCode.SEMANTIC_POSTCONDITION_VERIFIED.value: (
        "request_id", "request_digest", "repository", "operation",
        "readback_path", "verified_fields",
    ),
    ReasonCode.DISPATCH_CONFIRMED.value: (
        "request_id", "request_digest", "repository", "operation",
        "workflow_run", "exact_run_inventory",
    ),
    ReasonCode.RELEASE_WORKFLOW_SAFE_TO_RETRY.value: (
        "request_id", "request_digest", "repository", "operation",
        "mutation_evidence_sha256", "readback_path", "idempotency_key",
        "tag_name", "target_sha", "workflow_path", "tag_ref_sha", "tag_target_sha",
        "tag_message_matches", "workflow_matches", "workflow_id", "run_count",
        "failed_run_id", "failed_run_event", "failed_run_status",
        "failed_run_conclusion", "failed_run_ref", "failed_run_head_sha",
        "artifact_name", "artifact_inventory_complete", "artifact_count",
        "usable_artifact_count", "expired_artifact_count", "release_count", "draft_count",
    ),
}


def _payload(result: object) -> dict[str, Any]:
    if not isinstance(result, dict):
        return {}
    payload = result.get("payload")
    if isinstance(payload, dict):
        return payload
    return result


def _mutation_evidence(result: object) -> list[dict[str, Any]]:
    payload = _payload(result)
    evidence = payload.get("mutation_evidence")
    if not isinstance(evidence, list):
        data = payload.get("data")
        evidence = data.get("mutation_evidence") if isinstance(data, dict) else None
    return [item for item in evidence if isinstance(item, dict)] if isinstance(evidence, list) else []


def mutation_evidence_digest(evidence: list[dict[str, Any]]) -> str:
    encoded = json.dumps(evidence, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def classify_reconciliation_reason(
    record: dict[str, Any],
    result: dict[str, Any] | None = None,
    identity_mismatch_fields: list[str] | None = None,
) -> str:
    """Return one stable reason code; never infer that an ambiguous write succeeded."""
    reason = str(record.get("reason") or "").casefold()
    status = str(result.get("status") or record.get("terminal_status") or "").casefold() if isinstance(result, dict) else str(record.get("terminal_status") or "").casefold()
    operation = str(record.get("operation") or "")
    payload = _payload(result) if isinstance(result, dict) else _payload(record.get("terminal_result_payload"))
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    evidence = _mutation_evidence(result if isinstance(result, dict) else record.get("terminal_result_payload"))

    if identity_mismatch_fields or "identity mismatch" in reason or "differs from the immutable admission record" in reason:
        return ReasonCode.REQUEST_IDENTITY_MISMATCH.value
    if "conflicting terminal result" in reason:
        return ReasonCode.CONFLICTING_TERMINAL_RESULTS.value
    if status in {"dispatched_unmatched", "already_dispatched"} or operation == "workflow.dispatch":
        return ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value
    if status == "partial" or data.get("adoption_status") == "PARTIAL":
        if evidence and all(
            item.get("method") == "POST"
            and str(item.get("path") or "").rstrip("/").endswith("/git/blobs")
            and item.get("accepted") is True
            for item in evidence
        ):
            return ReasonCode.BLOB_ONLY_NO_REACHABLE_CANDIDATE.value
        return ReasonCode.REACHABLE_PARTIAL_WRITE.value
    if status == "result_unconfirmed":
        accepted = [item for item in evidence if item.get("accepted") is True or item.get("outcome") in {"accepted", "accepted_unreadable", "in_flight"}]
        if accepted and any(not item.get("readbacks") for item in accepted):
            return ReasonCode.READBACK_UNAVAILABLE.value
        if accepted and any(item.get("readbacks") for item in accepted):
            return ReasonCode.SEMANTIC_READBACK_UNVERIFIED.value
        return ReasonCode.UNKNOWN_MUTATION_OUTCOME.value
    return ReasonCode.UNKNOWN_MUTATION_OUTCOME.value


def reconciliation_key(repository: str, request_id: str, request_digest: str, reason_code: str) -> str:
    material = "\0".join((repository, request_id, request_digest, reason_code))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def build_reconciliation_notice(
    issue_number: int,
    record: dict[str, Any],
    owner: str,
    due_at: str,
    result: dict[str, Any] | None = None,
    diagnosis: dict[str, Any] | None = None,
) -> dict[str, Any]:
    evidence = _mutation_evidence(result if isinstance(result, dict) else record.get("terminal_result_payload"))
    payload = _payload(result) if isinstance(result, dict) else _payload(record.get("terminal_result_payload"))
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    reason_code = str((diagnosis or {}).get("reason_code") or record.get("reconciliation_reason_code") or classify_reconciliation_reason(record, result))
    request_id = str(record.get("request_id") or f"issue-{issue_number}")
    request_digest = str(record.get("request_digest") or "")
    repository = str(record.get("repository") or "")
    notice_evidence: dict[str, Any] = {
        "operation": str(record.get("operation") or payload.get("operation") or ""),
        "workflow_run": str(record.get("terminal_result_run") or (result or {}).get("workflow_run") or ""),
        "terminal_result_comment_id": str(record.get("terminal_result_comment_id") or ""),
        "mutation_count": len(evidence),
        "mutation_evidence_sha256": mutation_evidence_digest(evidence) if evidence else "",
    }
    destination_base_sha = data.get("destination_base_sha")
    if isinstance(destination_base_sha, str):
        notice_evidence["destination_base_sha"] = destination_base_sha
    readback_path = ""
    for item in evidence:
        for readback in item.get("readbacks", []) if isinstance(item.get("readbacks"), list) else []:
            if isinstance(readback, dict) and isinstance(readback.get("path"), str):
                readback_path = readback["path"]
    if readback_path:
        notice_evidence["readback_path"] = readback_path
    if isinstance(diagnosis, dict):
        notice_evidence.update(diagnosis.get("evidence") or {})
    required_evidence = list(
        REASON_REQUIRED_EVIDENCE.get(
            reason_code,
            REASON_REQUIRED_EVIDENCE[ReasonCode.UNKNOWN_MUTATION_OUTCOME.value],
        )
    )
    evidence_snapshot = {
        "request_id": request_id,
        "request_digest": request_digest,
        "repository": repository,
        **notice_evidence,
    }
    missing_evidence = [
        field for field in required_evidence
        if evidence_snapshot.get(field) in (None, "", [])
    ]
    return {
        "schema_version": 1,
        "reconciliation_key": reconciliation_key(repository, request_id, request_digest, reason_code),
        "issue_number": issue_number,
        "request_id": request_id,
        "request_digest": request_digest,
        "repository": repository,
        "operation": notice_evidence["operation"],
        "reason_code": reason_code,
        "source_reason_code": str(record.get("reconciliation_source_reason_code") or record.get("reconciliation_reason_code") or reason_code),
        "required_evidence": required_evidence,
        "evidence_complete": not missing_evidence,
        "missing_evidence": missing_evidence,
        "evidence": notice_evidence,
        "owner": owner,
        "due_at": due_at,
        "diagnosis_status": str((diagnosis or {}).get("status") or "pending"),
        "diagnosis_reason": str((diagnosis or {}).get("reason") or record.get("reason") or ""),
        "resolution": str((diagnosis or {}).get("resolution") or ""),
        "close_reason": str((diagnosis or {}).get("close_reason") or ""),
        "retry_authorized": (diagnosis or {}).get("retry_authorized") is True,
        "policy": str((diagnosis or {}).get("policy") or ("Exact published release verified; predecessor is completed and no retry is authorized." if (diagnosis or {}).get("resolution") == "published" else ("One retry is authorized only through retry_of_issue_number with the same semantic idempotency key; never recreate or retarget the immutable tag." if (diagnosis or {}).get("retry_authorized") is True else "Gateway request lifecycle is finalized; unresolved outcome is preserved for explicit future inspection; never replay an ambiguous mutation."))),
    }


def find_existing_reconciliation_notice(
    comments: list[dict[str, Any]], request_id: str, request_digest: str
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Find a trusted notice for the same immutable request; tolerate legacy notices."""
    matches = []
    for comment in comments:
        author = (comment.get("user") or {}).get("login")
        body = comment.get("body")
        if author not in TRUSTED_RECONCILIATION_AUTHORS or not isinstance(body, str) or not body.startswith(RECONCILIATION_MARKER):
            continue
        try:
            notice = json.loads(body[len(RECONCILIATION_MARKER):].strip())
        except (TypeError, ValueError):
            continue
        if not isinstance(notice, dict) or notice.get("request_id") != request_id:
            continue
        observed_digest = str(notice.get("request_digest") or "")
        if observed_digest and request_digest and observed_digest != request_digest:
            continue
        matches.append((comment, notice))
    return matches[-1] if matches else None


def render_reconciliation_notice(notice: dict[str, Any]) -> str:
    return RECONCILIATION_MARKER + "\n" + json.dumps(notice, ensure_ascii=False, sort_keys=True, indent=2)


def _unresolved(reason_code: str, reason: str, evidence: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "status": "unresolved",
        "reason_code": reason_code,
        "reason": reason,
        "resolution": "",
        "close_reason": None,
        "evidence": evidence or {},
        "retry_authorized": False,
    }


def merge_reconciliation_context(
    queue_record: dict[str, Any],
    reconciliation_record: dict[str, Any],
) -> dict[str, Any]:
    """Combine the latest immutable queue marker with its manual-review index.

    Queue-marker execution fields (attempt, dispatch authorization, preview/apply
    run identity, and pre-dispatch reason) remain authoritative. The
    reconciliation index contributes its diagnosis/evidence fields.
    """
    merged = dict(reconciliation_record)
    merged.update(queue_record)
    return merged




def _verify_update_branch_postcondition(
    repository: str,
    owner: str,
    name: str,
    pull_number: int,
    expected_head_sha: str,
    evidence: list[dict[str, Any]],
    read_public: Callable[[str, str], tuple[int | None, Any]],
    reason_code: str,
) -> dict[str, Any]:
    """Verify an accepted update-branch mutation using bounded public read-backs."""
    if not re.fullmatch(r"[0-9a-f]{40}", expected_head_sha):
        return _unresolved(reason_code, "Update-branch request lacks an exact expected head SHA.")

    readbacks = evidence[0].get("readbacks") if evidence and isinstance(evidence[0].get("readbacks"), list) else []
    prefix = f"/repos/{owner}/{name}/compare/"
    compare_path = next(
        (
            str(item.get("path") or "")
            for item in readbacks
            if isinstance(item, dict)
            and item.get("method") == "GET"
            and item.get("http_status") == 200
            and str(item.get("path") or "").startswith(prefix)
        ),
        "",
    )
    compare_suffix = compare_path[len(prefix):] if compare_path else ""
    match = re.fullmatch(r"([0-9a-f]{40})\.\.\.([0-9a-f]{40})", compare_suffix)
    if not match:
        return _unresolved(reason_code, "Accepted update-branch evidence lacks an exact base/head compare read-back path.")
    observed_base_sha, observed_head_sha = match.groups()

    pull_path = f"/repos/{owner}/{name}/pulls/{pull_number}"
    pull_status, pull = read_public(repository, pull_path)
    if pull_status != 200 or not isinstance(pull, dict):
        return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "The exact pull request could not be read after the accepted update-branch request.")
    if pull.get("state") != "open":
        return _unresolved(reason_code, "The pull request is no longer open; the update-branch postcondition cannot be attributed safely.")

    head = pull.get("head") if isinstance(pull.get("head"), dict) else {}
    base = pull.get("base") if isinstance(pull.get("base"), dict) else {}
    head_repo = head.get("repo") if isinstance(head.get("repo"), dict) else {}
    base_repo = base.get("repo") if isinstance(base.get("repo"), dict) else {}
    head_ref = head.get("ref")
    base_ref = base.get("ref")
    head_sha = head.get("sha")
    base_sha = base.get("sha")
    if (
        head_repo.get("full_name") != repository
        or base_repo.get("full_name") != repository
        or not isinstance(head_ref, str) or not head_ref
        or not isinstance(base_ref, str) or not base_ref
        or not isinstance(head_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", head_sha)
        or not isinstance(base_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", base_sha)
        or head_sha != observed_head_sha
    ):
        return _unresolved(reason_code, "Pull request head/base repository, ref, or SHA does not match the exact accepted update-branch evidence.")

    branch_path = f"/repos/{owner}/{name}/git/ref/heads/{urllib.parse.quote(head_ref, safe='/')}"
    branch_status, branch_ref = read_public(repository, branch_path)
    branch_object = branch_ref.get("object") if isinstance(branch_ref, dict) else None
    branch_sha = branch_object.get("sha") if isinstance(branch_object, dict) else None
    if branch_status != 200 or branch_sha != head_sha:
        return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "The exact PR head ref does not read back at the PR head SHA.")

    base_path = f"/repos/{owner}/{name}/git/ref/heads/{urllib.parse.quote(base_ref, safe='/')}"
    base_status, base_ref_data = read_public(repository, base_path)
    base_object = base_ref_data.get("object") if isinstance(base_ref_data, dict) else None
    current_base_sha = base_object.get("sha") if isinstance(base_object, dict) else None
    if base_status != 200 or current_base_sha != base_sha:
        return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "The PR base ref does not read back at the base SHA reported by the PR.")

    compare_status, compare = read_public(repository, compare_path)
    merge_base = compare.get("merge_base_commit") if isinstance(compare, dict) else None
    merge_base_sha = merge_base.get("sha") if isinstance(merge_base, dict) else None
    ahead_by = compare.get("ahead_by") if isinstance(compare, dict) else None
    behind_by = compare.get("behind_by") if isinstance(compare, dict) else None
    if (
        compare_status != 200
        or type(ahead_by) is not int
        or type(behind_by) is not int
        or merge_base_sha != observed_base_sha
    ):
        return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "The exact base/head compare read-back is incomplete or inconsistent.")

    common_evidence = {
        "pull_number": pull_number,
        "head_ref": head_ref,
        "head_sha": head_sha,
        "expected_old_head_sha": expected_head_sha,
        "base_ref": base_ref,
        "observed_base_sha": observed_base_sha,
        "current_base_sha": current_base_sha,
        "base_moved_since_update": current_base_sha != observed_base_sha,
        "compare_ahead_by": ahead_by,
        "compare_behind_by": behind_by,
        "merge_base_sha": merge_base_sha,
        "readback_paths": [pull_path, branch_path, base_path, compare_path],
    }

    if head_sha == expected_head_sha:
        if behind_by == 0:
            return {
                "status": "resolved",
                "reason_code": ReasonCode.SEMANTIC_POSTCONDITION_VERIFIED.value,
                "reason": "The PR head was already up to date with the exact base observed by the accepted update-branch request; no new commit was needed.",
                "resolution": "semantic_postcondition_verified",
                "close_reason": "completed",
                "evidence": {**common_evidence, "verified_fields": ["pull_request_head", "branch_ref", "base_ref", "compare_ancestry"], "no_update_needed": True},
                "retry_authorized": False,
            }
        return {
            "status": "resolved",
            "reason_code": ReasonCode.NO_REACHABLE_CHANGE.value,
            "reason": "The accepted update-branch request left the exact PR head unchanged and the observed base remains ahead; no reachable branch update is present and replay is not authorized.",
            "resolution": "no_reachable_change",
            "close_reason": "not_planned",
            "evidence": {**common_evidence, "verified_fields": ["unchanged_pull_request_head", "unchanged_branch_ref"], "no_reachable_change": True, "read_only_observation": "The PR head and exact branch ref remain at expected_head_sha while the observed base is still ahead."},
            "retry_authorized": False,
        }

    commit_path = f"/repos/{owner}/{name}/commits/{head_sha}"
    commit_status, commit = read_public(repository, commit_path)
    parents = commit.get("parents") if isinstance(commit, dict) else None
    parent_shas = [
        item.get("sha") for item in parents
        if isinstance(item, dict) and isinstance(item.get("sha"), str)
    ] if isinstance(parents, list) else []
    author = commit.get("author") if isinstance(commit, dict) and isinstance(commit.get("author"), dict) else {}
    author_login = author.get("login")
    labels = pull.get("labels") if isinstance(pull.get("labels"), list) else []
    label_names = {
        item.get("name") for item in labels
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }
    if (
        commit_status != 200
        or len(parent_shas) != 2
        or set(parent_shas) != {expected_head_sha, observed_base_sha}
        or not isinstance(author_login, str)
        or not author_login.endswith("[bot]")
        or "allow-automation-commits" not in label_names
        or behind_by != 0
        or ahead_by <= 0
    ):
        return _unresolved(
            reason_code,
            "The updated head lacks the exact two-parent ancestry, bot-author identity, automation authorization label, or up-to-date compare proof.",
            {**common_evidence, "commit_path": commit_path, "commit_parents": parent_shas, "commit_author_login": author_login, "automation_authorization_label_present": "allow-automation-commits" in label_names},
        )

    return {
        "status": "resolved",
        "reason_code": ReasonCode.SEMANTIC_POSTCONDITION_VERIFIED.value,
        "reason": "The exact PR head is the authorized update-branch merge commit: it preserves the previous PR head and the observed base as its two parents, and the live PR/ref/compare read-backs agree.",
        "resolution": "semantic_postcondition_verified",
        "close_reason": "completed",
        "evidence": {
            **common_evidence,
            "commit_path": commit_path,
            "commit_parents": parent_shas,
            "commit_author_login": author_login,
            "automation_authorization_label": "allow-automation-commits",
            "verified_fields": ["accepted_update_branch", "pull_request_head", "branch_ref", "base_ref", "compare_ancestry", "two_parent_update_commit", "bot_author", "automation_authorization_label"],
        },
        "retry_authorized": False,
    }



def _diagnose_release_workflow_retry(
    request: Any,
    record: dict[str, Any],
    result: dict[str, Any] | None,
    read_public: Callable[[str, str], tuple[int | None, Any]],
) -> dict[str, Any]:
    """Reconcile exact release publication evidence and authorize retries only for safe pre-dispatch cases."""
    repository = str(getattr(request, "repository", "") or record.get("repository") or "")
    params = getattr(request, "params", {}) or {}
    if not isinstance(params, dict) or repository.count("/") != 1:
        return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "Release request identity is incomplete.")
    if record.get("operation") != "rest.releases.publish_from_workflow" or record.get("repository") != repository:
        return _unresolved(ReasonCode.REQUEST_IDENTITY_MISMATCH.value, "Queue marker identity does not match the release request.")
    tag_name = params.get("tag_name")
    target_sha = params.get("target_sha")
    tag_message = params.get("tag_message")
    workflow_path = params.get("workflow_path")
    artifact_name = params.get("artifact_name")
    if (
        not isinstance(tag_name, str) or not tag_name
        or not isinstance(target_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", target_sha)
        or not isinstance(tag_message, str) or not tag_message
        or not isinstance(workflow_path, str) or not workflow_path.startswith(".github/workflows/")
        or not isinstance(artifact_name, str) or not artifact_name
    ):
        return _unresolved(ReasonCode.SEMANTIC_READBACK_UNVERIFIED.value, "Release request lacks exact tag, target, tag message, workflow, or artifact identity.")
    try:
        idempotency_key = release_workflow_idempotency_key(repository, params)
    except Exception:
        return _unresolved(ReasonCode.SEMANTIC_READBACK_UNVERIFIED.value, "Release request semantic idempotency key cannot be computed.")
    if record.get("idempotency_key") != idempotency_key:
        return _unresolved(ReasonCode.REQUEST_IDENTITY_MISMATCH.value, "Queue marker idempotency key does not match the release request.")

    terminal_payload = record.get("terminal_result_payload")
    terminal_status = record.get("terminal_status") or (result.get("status") if isinstance(result, dict) else None)
    if terminal_status not in {"RESULT_UNCONFIRMED", "failed"}:
        return _unresolved(ReasonCode.REQUEST_IDENTITY_MISMATCH.value, "Release predecessor is not an eligible terminal result.")
    predecessor_result = terminal_payload if isinstance(terminal_payload, dict) else {}
    if terminal_status == "failed" and (
        predecessor_result.get("error_category") != "EXECUTOR_REJECTED"
        or predecessor_result.get("executor_outcome") != "failure"
        or predecessor_result.get("stage") != "execution"
        or predecessor_result.get("retryable") is not False
    ):
        return _unresolved(
            ReasonCode.REQUEST_IDENTITY_MISMATCH.value,
            "Failed release predecessor is not an exact non-retryable executor rejection at the execution stage.",
        )
    mutation_evidence = record.get("mutation_evidence")
    if not isinstance(mutation_evidence, list):
        mutation_evidence = _mutation_evidence(result)
    if not isinstance(mutation_evidence, list):
        mutation_evidence = _mutation_evidence(terminal_payload)
    if not isinstance(mutation_evidence, list) or any(not isinstance(item, dict) for item in mutation_evidence):
        return _unresolved(ReasonCode.REACHABLE_PARTIAL_WRITE.value, "Release predecessor mutation evidence is incomplete.")
    repo_path = f"/repos/{repository}"
    expected_mutations = [f"{repo_path}/git/tags", f"{repo_path}/git/refs"]
    observed_mutations = [str(item.get("path") or "") for item in mutation_evidence]
    dispatch_workflow_id: int | None = None
    dispatch_run_id: int | None = None
    if terminal_status == "failed" and mutation_evidence:
        return _unresolved(
            ReasonCode.REACHABLE_PARTIAL_WRITE.value,
            "A failed executor predecessor is eligible for artifact reuse only when it proves zero target mutations.",
            {"mutation_count": len(mutation_evidence), "mutation_evidence_sha256": mutation_evidence_digest(mutation_evidence)},
        )
    accepted_tag_ref_pair = (
        len(mutation_evidence) >= 2
        and observed_mutations[:2] == expected_mutations
        and all(
            item.get("method") == "POST" and item.get("accepted") is True
            and item.get("outcome") == "accepted" and item.get("http_status") == 201
            for item in mutation_evidence[:2]
        )
    )
    if not mutation_evidence:
        mutation_mode = "no_target_mutations"
    elif len(mutation_evidence) == 2 and accepted_tag_ref_pair:
        mutation_mode = "tag_and_ref_created"
    elif len(mutation_evidence) == 3 and accepted_tag_ref_pair:
        dispatch = mutation_evidence[2]
        dispatch_match = re.fullmatch(
            re.escape(repo_path) + r"/actions/workflows/([1-9][0-9]*)/dispatches",
            str(dispatch.get("path") or ""),
        )
        readbacks = dispatch.get("readbacks")
        run_readbacks = [
            item for item in readbacks
            if isinstance(item, dict)
            and item.get("method") == "GET"
            and item.get("http_status") == 200
            and item.get("observation") == "read"
            and isinstance(item.get("path"), str)
        ] if isinstance(readbacks, list) else []
        run_matches = [
            re.fullmatch(re.escape(repo_path) + r"/actions/runs/([1-9][0-9]*)", item["path"])
            for item in run_readbacks
        ]
        run_matches = [item for item in run_matches if item is not None]
        if (
            dispatch.get("method") != "POST" or dispatch.get("accepted") is not True
            or dispatch.get("outcome") != "accepted" or dispatch.get("http_status") != 200
            or dispatch.get("retry_safe") is not False
            or dispatch_match is None or not isinstance(readbacks, list) or len(readbacks) != 1 or len(run_matches) != 1
        ):
            return _unresolved(
                ReasonCode.REACHABLE_PARTIAL_WRITE.value,
                "The third mutation is not one exact accepted workflow dispatch with a unique successful run read-back.",
                {"mutation_count": len(mutation_evidence), "mutation_evidence_sha256": mutation_evidence_digest(mutation_evidence)},
            )
        dispatch_workflow_id = int(dispatch_match.group(1))
        dispatch_run_id = int(run_matches[0].group(1))
        mutation_mode = "tag_ref_and_dispatch_created"
    else:
        return _unresolved(
            ReasonCode.REACHABLE_PARTIAL_WRITE.value,
            "The predecessor mutation evidence is neither the exact accepted tag/ref pair nor that pair followed by one correlated workflow dispatch.",
            {"mutation_count": len(mutation_evidence), "mutation_evidence_sha256": mutation_evidence_digest(mutation_evidence)},
        )
    mutation_sha = mutation_evidence_digest(mutation_evidence)

    def read(path: str) -> Any:
        status, payload = read_public(repository, path)
        if status != 200:
            raise RuntimeError("readback unavailable")
        return payload

    evidence: dict[str, Any] = {
        "operation": "rest.releases.publish_from_workflow",
        "idempotency_key": idempotency_key,
        "tag_name": tag_name,
        "target_sha": target_sha,
        "workflow_path": workflow_path,
        "artifact_name": artifact_name,
        "mutation_count": len(mutation_evidence),
        "mutation_evidence_sha256": mutation_sha,
        "mutation_mode": mutation_mode,
        "predecessor_terminal_status": terminal_status,
        "predecessor_error_category": predecessor_result.get("error_category"),
        "predecessor_executor_outcome": predecessor_result.get("executor_outcome"),
        "predecessor_stage": predecessor_result.get("stage"),
        "predecessor_retryable": predecessor_result.get("retryable"),
    }
    try:
        tag_ref_path = f"{repo_path}/git/ref/tags/{urllib.parse.quote(tag_name, safe='/')}"
        tag_ref = read(tag_ref_path)
        if not isinstance(tag_ref, dict) or tag_ref.get("ref") != f"refs/tags/{tag_name}":
            raise ValueError("tag ref is missing or mismatched")
        tag_object_ref = tag_ref.get("object") if isinstance(tag_ref.get("object"), dict) else {}
        tag_ref_sha = tag_object_ref.get("sha")
        if tag_object_ref.get("type") != "tag" or not isinstance(tag_ref_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", tag_ref_sha):
            raise ValueError("release tag is not an annotated tag")
        tag_object = read(f"{repo_path}/git/tags/{tag_ref_sha}")
        tag_target = tag_object.get("object") if isinstance(tag_object, dict) and isinstance(tag_object.get("object"), dict) else {}
        if (
            tag_object.get("tag") != tag_name
            or tag_object.get("message") != tag_message
            or tag_target.get("type") != "commit"
            or tag_target.get("sha") != target_sha
        ):
            raise ValueError("annotated tag metadata or target does not match the request")
        commit = read(f"{repo_path}/commits/{target_sha}")
        if not isinstance(commit, dict) or commit.get("sha") != target_sha:
            raise ValueError("tag target commit is not readable at the exact SHA")

        workflows_doc = read(f"{repo_path}/actions/workflows?per_page=100")
        workflows = workflows_doc.get("workflows") if isinstance(workflows_doc, dict) else None
        workflow_total = workflows_doc.get("total_count") if isinstance(workflows_doc, dict) else None
        if not isinstance(workflows, list) or any(not isinstance(item, dict) for item in workflows) or type(workflow_total) is not int or workflow_total != len(workflows) or workflow_total >= 100:
            raise RuntimeError("workflow inventory is incomplete")
        matching_workflows = [
            item for item in workflows
            if isinstance(item, dict) and item.get("path") == workflow_path and item.get("state") == "active"
        ]
        if len(matching_workflows) != 1 or type(matching_workflows[0].get("id")) is not int:
            raise ValueError("exact active release workflow is not unique")
        workflow_id = matching_workflows[0]["id"]
        if dispatch_workflow_id is not None and dispatch_workflow_id != workflow_id:
            raise ValueError("accepted workflow dispatch did not target the exact active release workflow")

        runs_path = f"{repo_path}/actions/workflows/{workflow_id}/runs?branch={urllib.parse.quote(tag_name, safe='')}&per_page=100"
        runs_doc = read(runs_path)
        workflow_runs = runs_doc.get("workflow_runs") if isinstance(runs_doc, dict) else None
        run_total = runs_doc.get("total_count") if isinstance(runs_doc, dict) else None
        if not isinstance(workflow_runs, list) or type(run_total) is not int or run_total != len(workflow_runs) or run_total != 1:
            raise ValueError("release tag does not have exactly one workflow run")
        run_stub = workflow_runs[0]
        run_id = run_stub.get("id") if isinstance(run_stub, dict) else None
        if type(run_id) is not int or run_id <= 0:
            raise ValueError("exact workflow run ID is missing")
        if dispatch_run_id is not None and run_id != dispatch_run_id:
            raise ValueError("tag workflow inventory does not contain the exact run returned by workflow dispatch")
        run = read(f"{repo_path}/actions/runs/{run_id}")
        expected_event = "workflow_dispatch" if mutation_mode == "tag_ref_and_dispatch_created" else "push"
        run_title = " ".join(
            value for value in (run.get("name"), run.get("display_title"))
            if isinstance(value, str)
        ) if isinstance(run, dict) else ""
        if (
            not isinstance(run, dict)
            or run.get("id") != run_id
            or run.get("workflow_id") != workflow_id
            or run.get("path") != workflow_path
            or run.get("event") != expected_event
            or run.get("status") != "completed"
            or run.get("conclusion") not in {"failure", "cancelled", "success"}
            or run.get("head_branch") != tag_name
            or run.get("head_sha") != target_sha
            or type(run.get("run_attempt")) is not int
            or run.get("run_attempt") != 1
            or (mutation_mode == "tag_ref_and_dispatch_created" and request.request_id not in run_title)
        ):
            raise ValueError("the exact release workflow run does not match the accepted tag-push or workflow-dispatch identity")
        artifacts_doc = read(f"{repo_path}/actions/runs/{run_id}/artifacts?per_page=100")
        artifacts = artifacts_doc.get("artifacts") if isinstance(artifacts_doc, dict) else None
        artifact_total = artifacts_doc.get("total_count") if isinstance(artifacts_doc, dict) else None
        if not isinstance(artifacts, list) or type(artifact_total) is not int or artifact_total != len(artifacts) or artifact_total >= 100:
            raise RuntimeError("artifact inventory is incomplete")
        if artifact_total > 1:
            raise ValueError("tag-push workflow run has multiple artifacts and cannot be safely retried")
        expired_artifact_count = 0
        usable_artifact_count = 0
        for artifact in artifacts:
            if (
                not isinstance(artifact, dict)
                or type(artifact.get("id")) is not int or artifact.get("id") <= 0
                or artifact.get("name") != artifact_name
                or type(artifact.get("expired")) is not bool
                or type(artifact.get("size_in_bytes")) is not int
                or artifact.get("size_in_bytes") <= 0
            ):
                raise ValueError("release workflow artifact name, expiry, or size is not verifiable")
            if mutation_mode == "tag_ref_and_dispatch_created":
                artifact_run = artifact.get("workflow_run") if isinstance(artifact.get("workflow_run"), dict) else {}
                if (
                    artifact_run.get("id") != run_id
                    or artifact_run.get("head_sha") != target_sha
                    or artifact_run.get("head_branch") != tag_name
                ):
                    raise ValueError("workflow artifact is not bound to the exact dispatched release run")
            if artifact["expired"]:
                expired_artifact_count += 1
            else:
                usable_artifact_count += 1
        releases_path = f"{repo_path}/releases?per_page=100"
        releases = read(releases_path)
        if not isinstance(releases, list) or any(not isinstance(item, dict) for item in releases) or len(releases) >= 100:
            raise RuntimeError("release inventory is incomplete")
        matching_releases = [item for item in releases if isinstance(item, dict) and item.get("tag_name") == tag_name]
        draft_releases = [item for item in matching_releases if item.get("draft") is True]
        published_releases = [item for item in matching_releases if item.get("draft") is False]
        if any(type(item.get("draft")) is not bool for item in matching_releases):
            raise ValueError("release draft/published state is not verifiable")
        if len(matching_releases) > 1 or len(draft_releases) > 0:
            evidence.update({
                "release_count": len(published_releases),
                "draft_count": len(draft_releases),
                "artifact_count": artifact_total,
                "artifact_inventory_complete": True,
                "usable_artifact_count": usable_artifact_count,
                "expired_artifact_count": expired_artifact_count,
                "readback_path": releases_path,
            })
            raise ValueError("multiple releases or a draft release already exist for the tag")

        retry_mode = "published" if published_releases else "rerun_failed_workflow"
        if not published_releases:
            if run.get("conclusion") == "success":
                if terminal_status != "failed":
                    raise ValueError("successful artifact reuse is limited to a failed pre-mutation executor attempt")
                if mutation_mode != "no_target_mutations":
                    raise ValueError("successful artifact reuse requires a predecessor with no target mutations")
                if artifact_total != 1 or usable_artifact_count != 1 or expired_artifact_count != 0:
                    raise ValueError("successful tag-push run must have exactly one unexpired distribution artifact")
                retry_mode = "reuse_successful_artifact"
            elif run.get("conclusion") in {"failure", "cancelled"}:
                if usable_artifact_count:
                    raise ValueError("failed workflow run has a usable distribution artifact")
            else:
                raise ValueError("tag-push workflow conclusion is not eligible for retry")
        exact_artifact = artifacts[0] if artifact_total == 1 else {}
        evidence.update({
            "tag_ref_sha": tag_ref_sha,
            "tag_target_sha": target_sha,
            "tag_message_matches": True,
            "workflow_matches": True,
            "workflow_id": workflow_id,
            "run_count": 1,
            "retry_mode": retry_mode,
            "failed_run_id": run_id,
            "failed_run_event": run.get("event"),
            "failed_run_status": "completed",
            "failed_run_conclusion": run.get("conclusion"),
            "failed_run_ref": f"refs/tags/{tag_name}",
            "failed_run_head_branch": tag_name,
            "failed_run_head_sha": target_sha,
            "failed_run_url": str(run.get("html_url") or ""),
            "artifact_count": artifact_total,
            "artifact_inventory_complete": True,
            "artifact_id": exact_artifact.get("id") if exact_artifact else None,
            "artifact_size_in_bytes": exact_artifact.get("size_in_bytes") if exact_artifact else None,
            "usable_artifact_count": usable_artifact_count,
            "expired_artifact_count": expired_artifact_count,
            "release_count": len(published_releases),
            "draft_count": len(draft_releases),
        })

        if published_releases:
            release = published_releases[0]
            assets = release.get("assets")
            requested_body = params.get("body")
            headings = re.findall(r"(?m)^## \[[^\]\r\n]+\] - \d{4}-\d{2}-\d{2}$", requested_body) if isinstance(requested_body, str) else []
            if len(headings) != 1:
                raise ValueError("release request body does not contain one exact dated changelog heading")
            changelog_heading = headings[0]
            release_notes_remainder = re.sub(
                r"\n{3,}", "\n\n", requested_body.replace(changelog_heading, "", 1)
            ).strip()
            expected_release_body = changelog_heading + ("\n\n" + release_notes_remainder if release_notes_remainder else "")
            observed_release_body = release.get("body") if isinstance(release.get("body"), str) else ""
            if (
                release.get("name") != tag_name
                or observed_release_body.strip() != expected_release_body.strip()
                or type(release.get("prerelease")) is not bool
                or release.get("prerelease") != ("-" in tag_name)
                or type(release.get("id")) is not int or release.get("id") <= 0
                or not isinstance(release.get("html_url"), str) or not release.get("html_url")
                or not isinstance(assets, list)
                or not assets
                or len(assets) >= 100
                or any(
                    not isinstance(asset, dict)
                    or type(asset.get("id")) is not int or asset.get("id") <= 0
                    or asset.get("state") != "uploaded"
                    or type(asset.get("size")) is not int
                    or asset.get("size") <= 0
                    or not isinstance(asset.get("name"), str)
                    or not asset.get("name")
                    or not isinstance(asset.get("digest"), str)
                    or not re.fullmatch(r"sha256:[0-9a-f]{64}", asset.get("digest"))
                    for asset in assets
                )
            ):
                raise ValueError("published release metadata or uploaded asset inventory does not match the request")
            if mutation_mode == "tag_ref_and_dispatch_created" and (
                run.get("conclusion") != "success"
                or artifact_total != 1
                or usable_artifact_count != 1
                or expired_artifact_count != 0
            ):
                raise ValueError("published workflow-dispatch release lacks one exact successful run and one unexpired named artifact")
            evidence.update({
                "workflow_run_id": run_id,
                "workflow_run_readback_path": f"{repo_path}/actions/runs/{run_id}",
                "workflow_event": run.get("event"),
                "artifact_readback_path": f"{repo_path}/actions/runs/{run_id}/artifacts?per_page=100",
                "artifact_id": artifacts[0].get("id") if artifacts else None,
                "artifact_name": artifact_name,
                "artifact_count": artifact_total,
                "release_id": release.get("id"),
                "release_url": str(release.get("html_url") or ""),
                "release_asset_count": len(assets),
                "release_asset_digests": sorted(asset["digest"] for asset in assets),
                "release_metadata_matches": True,
                "release_assets_complete": True,
                "readback_path": releases_path,
                "verified_fields": ["tag_name", "name", "body", "draft", "prerelease", "assets", "workflow_run", "artifact"],
            })
            return {
                "status": "resolved",
                "reason_code": ReasonCode.SEMANTIC_POSTCONDITION_VERIFIED.value,
                "reason": (
                    "The accepted workflow dispatch is correlated to the exact successful release run and named artifact; "
                    "the immutable tag and published Release metadata match, including uploaded asset SHA-256 digests."
                    if mutation_mode == "tag_ref_and_dispatch_created"
                    else "The exact release tag is already published with matching immutable metadata and a complete uploaded asset inventory."
                ),
                "resolution": "published",
                "close_reason": "completed",
                "retry_authorized": False,
                "evidence": evidence,
                "missing_evidence": [],
            }

        evidence["readback_path"] = runs_path
        if mutation_mode == "tag_ref_and_dispatch_created":
            return _unresolved(
                ReasonCode.SEMANTIC_READBACK_UNVERIFIED.value,
                "An accepted workflow dispatch has no fully verified published Release; no retry is authorized.",
                evidence,
            )
    except RuntimeError as exc:
        return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, f"Release read-only verification could not complete: {str(exc)[:180]}.", evidence)
    except (ValueError, TypeError, KeyError) as exc:
        return _unresolved(ReasonCode.SEMANTIC_READBACK_UNVERIFIED.value, f"Release read-only evidence is not safe for retry: {str(exc)[:180]}.", evidence)

    return {
        "status": "resolved",
        "reason_code": ReasonCode.RELEASE_WORKFLOW_SAFE_TO_RETRY.value,
        "reason": (
            "The immutable annotated tag matches the requested commit and tag message; the exact successful tag-push run has one unexpired artifact; the predecessor made no target mutations and no draft or published release exists. One retry may reuse this artifact and the existing semantic idempotency claim."
            if retry_mode == "reuse_successful_artifact"
            else "The immutable annotated tag matches the requested commit and tag message; exactly one terminal failed-or-cancelled tag-push run is verified; no usable artifact, draft, or published release exists. One workflow_dispatch retry may reuse this tag and the existing semantic idempotency claim."
        ),
        "resolution": "safe_to_retry",
        "close_reason": "not_planned",
        "retry_authorized": True,
        "evidence": evidence,
        "missing_evidence": [],
    }

def _diagnose_release_create(
    repository: str,
    owner: str,
    name: str,
    params: dict[str, Any],
    data: dict[str, Any],
    read_public: Callable[[str, str], tuple[int | None, Any]],
    reason_code: str,
) -> dict[str, Any]:
    tag_name = params.get("tag_name")
    expected_target_sha = data.get("target_sha")
    expected_release_id = data.get("id")
    expected_draft = params.get("draft", True)
    expected_prerelease = params.get("prerelease")
    if (
        not isinstance(tag_name, str) or not tag_name
        or params.get("name") != tag_name
        or not isinstance(params.get("body"), str)
        or type(expected_draft) is not bool
        or type(expected_prerelease) is not bool
        or type(expected_release_id) is not int or expected_release_id <= 0
        or not isinstance(expected_target_sha, str)
        or not re.fullmatch(r"[0-9a-f]{40}", expected_target_sha)
        or (params.get("target_commitish") is not None and params.get("target_commitish") != expected_target_sha)
    ):
        return _unresolved(
            ReasonCode.SEMANTIC_READBACK_UNVERIFIED.value,
            "Release creation request or terminal result lacks exact tag, notes, draft, prerelease, or target SHA identity.",
        )

    encoded_tag = urllib.parse.quote(tag_name, safe="")
    release_path = f"/repos/{repository}/releases/tags/{encoded_tag}"
    release_status, release = read_public(repository, release_path)
    if release_status != 200 or not isinstance(release, dict):
        return _unresolved(
            ReasonCode.READBACK_UNAVAILABLE.value,
            "The exact release-by-tag read-back is unavailable; release creation remains unresolved and must not be replayed.",
            {"readback_path": release_path, "http_status": release_status, "tag_name": tag_name},
        )

    verified_fields = ("tag_name", "name", "body", "draft", "prerelease")
    expected_values = {
        "tag_name": tag_name,
        "name": tag_name,
        "body": params["body"],
        "draft": expected_draft,
        "prerelease": expected_prerelease,
    }
    mismatches = [field for field in verified_fields if release.get(field) != expected_values[field]]
    if release.get("id") != expected_release_id:
        mismatches.append("id")
    if mismatches:
        return _unresolved(
            ReasonCode.SEMANTIC_READBACK_UNVERIFIED.value,
            "The release exists, but its exact metadata does not match the immutable Gateway request.",
            {"readback_path": release_path, "mismatched_fields": mismatches, "release_id": release.get("id")},
        )

    ref_path = f"/repos/{repository}/git/ref/tags/{encoded_tag}"
    ref_status, ref = read_public(repository, ref_path)
    if ref_status != 200 or not isinstance(ref, dict) or not isinstance(ref.get("object"), dict):
        return _unresolved(
            ReasonCode.READBACK_UNAVAILABLE.value,
            "The exact release tag ref could not be read back; the release target remains unverified.",
            {"readback_path": ref_path, "http_status": ref_status},
        )
    tag_object = ref["object"]
    tag_object_sha = tag_object.get("sha")
    if not isinstance(tag_object_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", tag_object_sha):
        return _unresolved(ReasonCode.SEMANTIC_READBACK_UNVERIFIED.value, "The release tag ref returned an invalid object SHA.")

    if tag_object.get("type") == "tag":
        tag_path = f"/repos/{repository}/git/tags/{tag_object_sha}"
        tag_status, tag = read_public(repository, tag_path)
        target = tag.get("object") if isinstance(tag, dict) and isinstance(tag.get("object"), dict) else {}
        observed_target_sha = target.get("sha")
        if (
            tag_status != 200 or not isinstance(tag, dict)
            or tag.get("tag") != tag_name
            or target.get("type") != "commit"
            or observed_target_sha != expected_target_sha
        ):
            return _unresolved(
                ReasonCode.SEMANTIC_READBACK_UNVERIFIED.value,
                "The annotated release tag does not resolve to the exact target commit recorded by the executor.",
                {"readback_path": tag_path, "http_status": tag_status, "tag_object_sha": tag_object_sha},
            )
        tag_readback_path = tag_path
    elif tag_object.get("type") == "commit":
        observed_target_sha = tag_object_sha
        tag_readback_path = ref_path
        if observed_target_sha != expected_target_sha:
            return _unresolved(
                ReasonCode.SEMANTIC_READBACK_UNVERIFIED.value,
                "The release tag ref does not resolve to the exact target commit recorded by the executor.",
                {"readback_path": ref_path, "observed_target_sha": observed_target_sha},
            )
    else:
        return _unresolved(ReasonCode.SEMANTIC_READBACK_UNVERIFIED.value, "The release tag ref points to an unsupported Git object type.")

    return {
        "status": "resolved",
        "reason_code": ReasonCode.SEMANTIC_POSTCONDITION_VERIFIED.value,
        "reason": "The release metadata and exact tag target match the immutable release-create request.",
        "resolution": "release_created",
        "close_reason": "completed",
        "evidence": {
            "readback_path": release_path,
            "tag_readback_path": tag_readback_path,
            "verified_fields": list(verified_fields) + ["target_sha"],
            "release_id": release.get("id"),
            "tag_name": tag_name,
            "target_sha": expected_target_sha,
            "tag_object_sha": tag_object_sha,
        },
        "retry_authorized": False,
    }


def _diagnose_workflow_dispatch_without_run_id(
    request: Any,
    record: dict[str, Any],
    payload: dict[str, Any],
    data: dict[str, Any],
    read_public: Callable[[str, str], tuple[int | None, Any]],
    repository: str,
    owner: str,
    name: str,
    request_id: str,
    params: dict[str, Any],
) -> dict[str, Any]:
    """Correlate a dispatch without an executor run ID using a complete bounded inventory."""
    workflow = params.get("workflow")
    target_ref = params.get("ref")
    request_id_input = params.get("request_id_input")
    inputs = params.get("inputs")
    if not (
        isinstance(workflow, str) and workflow
        and isinstance(target_ref, str) and target_ref
        and isinstance(request_id_input, str) and request_id_input
        and isinstance(inputs, dict)
        and record.get("request_id") == request_id
        and record.get("repository") == repository
        and record.get("operation") == "workflow.dispatch"
        and payload.get("request_id", request_id) == request_id
        and payload.get("repository", repository) == repository
        and payload.get("operation", "workflow.dispatch") == "workflow.dispatch"
        and data.get("request_id", request_id) == request_id
    ):
        return _unresolved(
            ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value,
            "Dispatch result lacks the immutable request identity and workflow/ref/input contract needed for inventory reconciliation.",
        )

    workflow_path = workflow if workflow.startswith(".github/workflows/") else f".github/workflows/{workflow}"
    if not workflow_path.endswith((".yml", ".yaml")) or ".." in workflow_path.split("/"):
        return _unresolved(ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value, "Dispatch request contains an invalid workflow path.")

    workflow_status, workflow_metadata = read_public(
        repository,
        f"/repos/{owner}/{name}/actions/workflows/{urllib.parse.quote(workflow, safe='/')}",
    )
    if (
        workflow_status != 200
        or not isinstance(workflow_metadata, dict)
        or type(workflow_metadata.get("id")) is not int
        or workflow_metadata.get("path") != workflow_path
    ):
        return _unresolved(
            ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value,
            "The exact target workflow metadata could not be verified; dispatch inventory is incomplete.",
            {"exact_run_inventory": {"workflow_http_status": workflow_status, "workflow_path": workflow_path}},
        )

    workflow_id = workflow_metadata["id"]
    inventory: list[dict[str, Any]] = []
    total_count: int | None = None
    page_size = 100
    max_pages = 10
    for page in range(1, max_pages + 1):
        query = urllib.parse.urlencode({"event": "workflow_dispatch", "per_page": page_size, "page": page})
        path = f"/repos/{owner}/{name}/actions/workflows/{workflow_id}/runs?{query}"
        status, response = read_public(repository, path)
        if (
            status != 200 or not isinstance(response, dict)
            or type(response.get("total_count")) is not int
            or not isinstance(response.get("workflow_runs"), list)
        ):
            return _unresolved(
                ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value,
                "The target workflow-run inventory could not be read completely; no absence or success is inferred.",
                {"exact_run_inventory": {"workflow_id": workflow_id, "page": page, "http_status": status}},
            )
        page_total = response["total_count"]
        if total_count is None:
            total_count = page_total
            if total_count > page_size * max_pages:
                return _unresolved(
                    ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value,
                    "The target workflow-run inventory exceeds the bounded 1,000-run verification limit.",
                    {"exact_run_inventory": {"workflow_id": workflow_id, "total_count": total_count, "complete": False}},
                )
        elif page_total != total_count:
            return _unresolved(
                ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value,
                "The target workflow-run inventory changed during pagination; completeness cannot be proven.",
                {"exact_run_inventory": {"workflow_id": workflow_id, "complete": False}},
            )
        page_runs = response["workflow_runs"]
        if any(not isinstance(item, dict) for item in page_runs):
            return _unresolved(
                ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value,
                "The target workflow-run inventory contains malformed entries.",
                {"exact_run_inventory": {"workflow_id": workflow_id, "complete": False}},
            )
        inventory.extend(page_runs)
        if len(inventory) >= total_count:
            break
        if not page_runs:
            return _unresolved(
                ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value,
                "The target workflow-run inventory ended before its reported total count.",
                {"exact_run_inventory": {"workflow_id": workflow_id, "observed_count": len(inventory), "total_count": total_count, "complete": False}},
            )
    if total_count is None or len(inventory) != total_count:
        return _unresolved(
            ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value,
            "The target workflow-run inventory is incomplete after the bounded pagination window.",
            {"exact_run_inventory": {"workflow_id": workflow_id, "observed_count": len(inventory), "total_count": total_count, "complete": False}},
        )
    first_page_query = urllib.parse.urlencode({"event": "workflow_dispatch", "per_page": page_size, "page": 1})
    first_page_status, first_page_readback = read_public(
        repository,
        f"/repos/{owner}/{name}/actions/workflows/{workflow_id}/runs?{first_page_query}",
    )
    first_page_ids = [item.get("id") for item in inventory[:page_size]]
    reread_ids = (
        [item.get("id") for item in first_page_readback.get("workflow_runs", [])]
        if isinstance(first_page_readback, dict) and isinstance(first_page_readback.get("workflow_runs"), list)
        else None
    )
    if (
        first_page_status != 200
        or not isinstance(first_page_readback, dict)
        or first_page_readback.get("total_count") != total_count
        or reread_ids != first_page_ids
    ):
        return _unresolved(
            ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value,
            "The target workflow-run inventory changed during verification; a stable complete snapshot could not be established.",
            {"exact_run_inventory": {"workflow_id": workflow_id, "total_count": total_count, "complete": False, "stable": False}},
        )

    matching = [
        run for run in inventory
        if request_id in str(run.get("name") or run.get("display_title") or "")
    ]
    if len(matching) > 1:
        return _unresolved(
            ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value,
            "Multiple target workflow runs contain the immutable request ID; duplicate dispatch cannot be resolved automatically.",
            {"exact_run_inventory": {"workflow_id": workflow_id, "matching_run_ids": [run.get("id") for run in matching], "total_count": total_count, "complete": True}},
        )
    if len(matching) == 1:
        run = matching[0]
        observed_name = str(run.get("name") or run.get("display_title") or "")
        if not (
            type(run.get("id")) is int and run.get("id") > 0
            and run.get("workflow_id") == workflow_id
            and run.get("path") == workflow_path
            and run.get("event") == "workflow_dispatch"
            and run.get("head_branch") == target_ref
            and request_id in observed_name
        ):
            return _unresolved(
                ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value,
                "A request-correlated run exists but its workflow, event, or target ref does not match the immutable request.",
                {"exact_run_inventory": {
                    "run_id": run.get("id"), "workflow_id": run.get("workflow_id"),
                    "workflow_path": run.get("path"), "event": run.get("event"),
                    "head_branch": run.get("head_branch"), "name": observed_name[:300],
                    "total_count": total_count, "complete": True,
                }},
            )
        run_id = run["id"]
        return {
            "status": "resolved",
            "reason_code": ReasonCode.DISPATCH_CONFIRMED.value,
            "reason": "A complete target workflow inventory contains exactly one run correlated to the immutable request ID, workflow, event, and ref.",
            "resolution": "dispatch_confirmed",
            "close_reason": "completed",
            "evidence": {
                "run_id": run_id,
                "run_url": f"https://github.com/{repository}/actions/runs/{run_id}",
                "workflow_id": workflow_id,
                "workflow_path": workflow_path,
                "request_id": request_id,
                "event": run.get("event"),
                "head_branch": run.get("head_branch"),
                "status": run.get("status"),
                "conclusion": run.get("conclusion"),
                "exact_run_inventory": f"complete:{total_count}:match:{run_id}",
            },
            "retry_authorized": False,
        }

    terminal_at = record.get("terminal_at")
    try:
        terminal_time = datetime.fromisoformat(str(terminal_at).replace("Z", "+00:00"))
        if terminal_time.tzinfo is None:
            terminal_time = terminal_time.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return _unresolved(
            ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value,
            "No matching run was found, but the terminal timestamp is missing or invalid; eventual consistency cannot be excluded.",
            {"exact_run_inventory": {"workflow_id": workflow_id, "total_count": total_count, "complete": True, "matching_runs": 0}},
        )
    if datetime.now(timezone.utc) - terminal_time < timedelta(minutes=10):
        return _unresolved(
            ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value,
            "No matching run is currently visible, but the terminal result is within the ten-minute workflow inventory consistency window.",
            {"exact_run_inventory": {"workflow_id": workflow_id, "total_count": total_count, "complete": True, "matching_runs": 0, "consistency_window_elapsed": False}},
        )
    return {
        "status": "resolved",
        "reason_code": ReasonCode.NO_REACHABLE_CHANGE.value,
        "reason": "A complete bounded inventory of the exact target workflow contains no run carrying this request ID after the consistency window; no target workflow dispatch occurred.",
        "resolution": "no_target_mutation",
        "close_reason": "not_planned",
        "evidence": {
            "read_only_observation": f"workflow_id={workflow_id}; workflow_path={workflow_path}; target_ref={target_ref}; event=workflow_dispatch; complete_inventory_count={total_count}; request_id_matches=0; consistency_window_elapsed=true",
            "exact_run_inventory": f"complete:{total_count}:no-match:{request_id}",
            "workflow_id": workflow_id,
            "workflow_path": workflow_path,
            "target_ref": target_ref,
            "inventory_count": total_count,
            "matching_run_count": 0,
        },
        "retry_authorized": False,
    }


def diagnose_read_only(
    request: Any,
    record: dict[str, Any],
    result: dict[str, Any] | None,
    read_public: Callable[[str, str], tuple[int | None, Any]],
    identity_mismatch_fields: list[str] | None = None,
) -> dict[str, Any]:
    """Run only bounded, public-target GET diagnostics for registered safe postconditions."""
    reason_code = classify_reconciliation_reason(record, result, identity_mismatch_fields)
    request_id = str(record.get("request_id") or "")
    request_digest = str(record.get("request_digest") or "")
    repository = str(getattr(request, "repository", "") or record.get("repository") or "")
    if repository.count("/") != 1:
        return _unresolved(reason_code, "Target repository identity is incomplete; read-only diagnosis was withheld.")
    owner, name = repository.split("/", 1)
    if not owner or not name or any(ch.isspace() for ch in repository):
        return _unresolved(reason_code, "Target repository identity is invalid; read-only diagnosis was withheld.")

    # A source/admission identity mismatch is known to occur before queue dispatch
    # only when the immutable marker proves attempt zero and no queue or result run.
    if reason_code == ReasonCode.REQUEST_IDENTITY_MISMATCH.value:
        evidence = _mutation_evidence(result if isinstance(result, dict) else record.get("terminal_result_payload"))
        try:
            attempt = int(record.get("attempt", -1))
            mutation_count = int(record.get("mutation_count", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            attempt, mutation_count = -1, -1
        if (
            attempt == 0
            and not record.get("queue_run_id")
            and not record.get("terminal_result_comment_id")
            and not record.get("mutation_evidence_sha256")
            and mutation_count==0
            and not evidence
            and record.get("dispatch_authorized") is True
        ):
            return {
                "status": "resolved",
                "reason_code": ReasonCode.NO_REACHABLE_CHANGE.value,
                "reason": "Immutable admission identity mismatch was detected before queue dispatch; the marker proves attempt zero and no Apply run or mutation evidence.",
                "resolution": "no_target_mutation",
                "close_reason": "not_planned",
                "evidence": {"attempt": 0, "queue_run_id": "", "mutation_count": 0, "request_id": request_id, "request_digest": request_digest},
                "retry_authorized": False,
            }
        return _unresolved(reason_code, "Identity mismatch lacks complete pre-dispatch evidence; owner reconciliation remains required.")

    operation = getattr(request, "operation", None)
    params = getattr(request, "params", {}) or {}
    if operation == "rest.releases.publish_from_workflow":
        return _diagnose_release_workflow_retry(request, record, result, read_public)

    result_source = result if isinstance(result, dict) else record.get("terminal_result_payload")
    payload = _payload(result_source)
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    if (
        operation == "bootstrap.adoption"
        and params.get("operation") == "template_update_apply"
        and payload.get("status") == "partial"
        and data.get("adoption_status") == "PARTIAL"
        and data.get("error_code") == "BOOTSTRAP_UNEXPECTED_EXCEPTION"
        and data.get("stage") == "template_update_apply"
        and data.get("source_commit") == "876d8c1164c120be2a3c0fba8c6c67045ab32bc2"
        and "ValueError: not enough values to unpack (expected 3, got 2)" in str(data.get("summary") or "")
        and isinstance(params.get("destination_base_sha"), str)
        and re.fullmatch(r"[0-9a-f]{40}", params["destination_base_sha"])
        and isinstance(params.get("plan_digest"), str)
        and SHA256_RE.fullmatch(params["plan_digest"])
        and isinstance(params.get("idempotency_key"), str)
    ):
        repository_status, repository_data = read_public(repository, f"/repos/{owner}/{name}")
        default_branch = repository_data.get("default_branch") if repository_status == 200 and isinstance(repository_data, dict) else None
        if not isinstance(default_branch, str) or not default_branch:
            return _unresolved(reason_code, "The exact legacy Bootstrap Apply failure was recognized, but the target default branch could not be read.")
        encoded_branch = urllib.parse.quote(default_branch, safe="")
        ref_status, ref_data = read_public(repository, f"/repos/{owner}/{name}/git/ref/heads/{encoded_branch}")
        observed_sha = ((ref_data.get("object") or {}).get("sha") if ref_status == 200 and isinstance(ref_data, dict) else None)
        if observed_sha != params["destination_base_sha"]:
            return _unresolved(reason_code, "The target default branch no longer matches the exact Preview base; the legacy Apply failure cannot be retried.")
        evidence_document = {
            "repository": repository,
            "source_commit": data["source_commit"],
            "destination_base_sha": params["destination_base_sha"],
            "plan_digest": params["plan_digest"],
            "idempotency_key": params["idempotency_key"],
            "error_code": data["error_code"],
            "error_signature": "ValueError:not-enough-values-expected-3-got-2",
            "default_branch": default_branch,
            "observed_default_branch_sha": observed_sha,
            "reachable_mutations": 0,
            "readback_count": 2,
        }
        evidence_sha256 = hashlib.sha256(
            json.dumps(evidence_document, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        proof = {
            "verified": True,
            "verifier_id": "gh021-v1013-apply-prewrite-v1",
            "no_reachable_change": True,
            "automatic_replay_allowed": False,
            "retry_authorized": True,
            "reachable_mutations": 0,
            "readback_count": 2,
            "evidence_sha256": evidence_sha256,
            "target_state_sha256": hashlib.sha256(
                f"{repository}:{default_branch}:{observed_sha}".encode("utf-8")
            ).hexdigest(),
            "observed_default_branch_sha": observed_sha,
            "default_branch": default_branch,
            "error_signature": evidence_document["error_signature"],
        }
        return {
            "status": "resolved",
            "reason_code": ReasonCode.NO_REACHABLE_CHANGE.value,
            "reason": "The exact Bootstrap v1.0.13 Apply tuple-compatibility failure occurred before target writes; the default branch read-back still matches the immutable Preview base. One explicit predecessor-bound retry is authorized.",
            "resolution": "no_target_mutation",
            "close_reason": "not_planned",
            "evidence": {
                "request_id": request_id,
                "request_digest": request_digest,
                "repository": repository,
                "operation": "bootstrap.adoption",
                "source_commit": data.get("source_commit"),
                "destination_base_sha": params.get("destination_base_sha"),
                "plan_digest": params.get("plan_digest"),
                "idempotency_key": params.get("idempotency_key"),
                "read_only_observation": "bootstrap_apply:legacy_v1_0_13_tuple_compatibility_failure:empty_target_mutation_journal:default_branch_unchanged",
                "target_mutation_count": 0,
                "default_branch_readback_sha": observed_sha,
                "mutation_evidence_sha256": evidence_sha256,
                "reconciliation_proof": proof,
                "terminal_result_comment_id": str(record.get("terminal_result_comment_id") or ""),
                "workflow_run": str(record.get("terminal_result_run") or ""),
            },
            "retry_authorized": True,
        }
    if (
        operation == "bootstrap.adoption"
        and params.get("operation") == "template_update_apply"
        and payload.get("status") == "error"
        and data.get("adoption_status") == "FAILED_NO_TARGET_MUTATION"
        and data.get("no_writes") is True
        and data.get("writes_performed") is False
        and is_verified_no_reachable_change(payload.get("capability_id"), operation, data)
    ):
        proof = data["reconciliation"]
        return {
            "status": "resolved",
            "reason_code": ReasonCode.NO_REACHABLE_CHANGE.value,
            "reason": "Bootstrap Template Update Apply failed before any target mutation; the trusted empty mutation journal and exact default-branch read-back prove no target change. One explicit predecessor-bound retry is authorized.",
            "resolution": "no_target_mutation",
            "close_reason": "not_planned",
            "evidence": {
                "request_id": request_id,
                "request_digest": request_digest,
                "repository": repository,
                "operation": "bootstrap.adoption",
                "source_commit": data.get("source_commit"),
                "destination_base_sha": data.get("destination_base_sha"),
                "plan_digest": data.get("plan_digest"),
                "idempotency_key": data.get("idempotency_key"),
                "read_only_observation": "bootstrap_apply:empty_target_mutation_journal:default_branch_unchanged",
                "terminal_result_comment_id": str(record.get("terminal_result_comment_id") or ""),
                "workflow_run": str(record.get("terminal_result_run") or ""),
                "target_mutation_count": proof.get("reachable_mutations"),
                "default_branch_readback_sha": proof.get("observed_default_branch_sha"),
                "mutation_evidence_sha256": proof.get("evidence_sha256"),
                "target_state_sha256": proof.get("target_state_sha256"),
            },
            "retry_authorized": True,
        }
    if (
        operation == "bootstrap.adoption"
        and params.get("operation") == "template_update_preview"
        and payload.get("status") == "error"
        and data.get("adoption_status") == "TEMPLATE_UPDATE_PREVIEW_FAILED"
        and data.get("stage") == "template_update_preview"
        and data.get("no_writes") is True
        and data.get("writes_performed") is False
        and data.get("retryable") is False
        and record.get("mutation_count", 0) == 0
    ):
        workflow_run = str(record.get("terminal_result_run") or "")
        return {
            "status": "resolved",
            "reason_code": ReasonCode.NO_REACHABLE_CHANGE.value,
            "reason": "Bootstrap Template Update Preview failed before any write; the terminal result explicitly confirms no_writes=true, writes_performed=false, and zero mutations.",
            "resolution": "no_target_mutation",
            "close_reason": "not_planned",
            "evidence": {
                "request_id": request_id,
                "request_digest": request_digest,
                "repository": repository,
                "operation": "bootstrap.adoption",
                "read_only_observation": "template_update_preview:TEMPLATE_UPDATE_PREVIEW_FAILED:no_writes=true:writes_performed=false:mutation_count=0",
                "terminal_result_comment_id": str(record.get("terminal_result_comment_id") or ""),
                "workflow_run": workflow_run,
                "mutation_count": 0,
                "no_writes": True,
                "writes_performed": False,
            },
            "retry_authorized": False,
        }
    evidence = _mutation_evidence(result_source)
    update_branch_accepted = False

    # A malformed batch authorization is rejected before the queue creates an
    # Apply run. The preview run is read-only and is not mutation evidence.
    if (
        operation == "rest.refs.delete"
        and "batch authorization contains a malformed branch entry" in str(record.get("reason") or "").casefold()
    ):
        try:
            attempt = int(record.get("attempt", -1))
            mutation_count = int(record.get("mutation_count", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            attempt, mutation_count = -1, -1
        if (
            attempt == 0
            and record.get("dispatch_authorized") is True
            and not record.get("queue_run_id")
            and not record.get("terminal_result_comment_id")
            and not record.get("terminal_result_run")
            and not record.get("mutation_evidence_sha256")
            and mutation_count == 0
            and not evidence
        ):
            return {
                "status": "resolved",
                "reason_code": ReasonCode.NO_REACHABLE_CHANGE.value,
                "reason": "Batch authorization was rejected before queue dispatch; attempt zero and the absence of an Apply run or mutation evidence prove that no target mutation occurred.",
                "resolution": "no_target_mutation",
                "close_reason": "not_planned",
                "evidence": {
                    "queue_attempt": 0,
                    "read_only_observation": "BATCH_AUTHORIZATION_INVALID before Apply dispatch; no queue run, terminal result, or mutation evidence exists",
                },
                "retry_authorized": False,
            }

    # Preview-only marker conflicts do not represent an Apply attempt. Resolve only
    # when every execution signal is absent and the immutable attempt count is zero.
    if "queue marker history conflicts on immutable field preview_run" in str(record.get("reason") or "").casefold():
        try:
            attempt = int(record.get("attempt", -1))
            mutation_count = int(record.get("mutation_count", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            attempt, mutation_count = -1, -1
        if (
            attempt == 0
            and record.get("dispatch_authorized") is True
            and not record.get("queue_run_id")
            and not record.get("terminal_result_comment_id")
            and not record.get("terminal_result_run")
            and not record.get("mutation_evidence_sha256")
            and mutation_count == 0
            and not evidence
        ):
            return {
                "status": "resolved",
                "reason_code": ReasonCode.NO_REACHABLE_CHANGE.value,
                "reason": "Only the read-only preview run marker conflicted; no Apply queue run, terminal result, or mutation evidence exists.",
                "resolution": "no_target_mutation",
                "close_reason": "not_planned",
                "evidence": {
                    "queue_attempt": 0,
                    "read_only_observation": "conflicting preview_run markers only; no Apply run, terminal result, or mutation evidence",
                },
                "retry_authorized": False,
            }

    if operation == "bootstrap.self_adoption" and params.get("operation") == "preview":
        preview = data.get("result") if isinstance(data.get("result"), dict) else {}
        try:
            mutation_count = int(record.get("mutation_count", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            mutation_count = -1
        if (
            preview.get("status") in {"BLOCKED", "PREVIEW_FAILED"}
            and preview.get("no_writes") is True
            and preview.get("writes_performed") is False
            and preview.get("operations") == []
            and preview.get("changed_paths") == []
            and (preview.get("status") != "PREVIEW_FAILED" or preview.get("retryable") is False)
            and mutation_count == 0
            and not record.get("mutation_evidence_sha256")
            and not evidence
        ):
            return {
                "status": "resolved",
                "reason_code": ReasonCode.NO_REACHABLE_CHANGE.value,
                "reason": "The GH-021 self-adoption Preview returned a terminal BLOCKED/no-write result; the immutable record and empty mutation journal prove no adoption mutation occurred.",
                "resolution": "no_target_mutation",
                "close_reason": "completed",
                "evidence": {
                    "mutation_count": 0,
                    "read_only_observation": "GH-021 bootstrap.self_adoption operation=preview; result is BLOCKED with no_writes=true, writes_performed=false, operations=[], changed_paths=[], and no mutation evidence",
                },
                "retry_authorized": False,
            }

    if operation == "bootstrap.adoption" and params.get("operation") == "preview":
        try:
            mutation_count = int(record.get("mutation_count", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            mutation_count = -1
        source_commit = params.get("source_commit")
        source_matches = isinstance(source_commit, str) and data.get("source_commit") == source_commit
        no_mutation_evidence = (
            mutation_count == 0
            and not record.get("mutation_evidence_sha256")
            and not evidence
        )
        if source_matches and no_mutation_evidence and data.get("writes_performed") is False:
            plan_summary = data.get("plan_summary") if isinstance(data.get("plan_summary"), dict) else {}
            if (
                payload.get("status") == "ok"
                and data.get("adoption_status") == "READY"
                and plan_summary.get("status") == "READY"
                and isinstance(data.get("destination_base_sha"), str)
                and re.fullmatch(r"[0-9a-f]{40}", data["destination_base_sha"])
                and isinstance(data.get("plan_digest"), str)
                and SHA256_RE.fullmatch(data["plan_digest"])
            ):
                return {
                    "status": "resolved",
                    "reason_code": ReasonCode.NO_REACHABLE_CHANGE.value,
                    "reason": "The GH-021 initial-adoption Preview completed READY; its terminal result and empty mutation journal prove that no target write occurred.",
                    "resolution": "no_target_mutation",
                    "close_reason": "completed",
                    "evidence": {
                        "source_commit": source_commit,
                        "destination_base_sha": data["destination_base_sha"],
                        "plan_digest": data["plan_digest"],
                        "adoption_status": "READY",
                        "plan_status": "READY",
                        "operation_count": plan_summary.get("operation_count", 0),
                        "changed_paths_count": plan_summary.get("changed_paths_count", 0),
                        "writes_performed": False,
                        "mutation_count": 0,
                        "read_only_observation": "GH-021 bootstrap.adoption operation=preview; adoption_status=READY; writes_performed=false; mutation_count=0; no mutation evidence",
                    },
                    "retry_authorized": False,
                }

            preview = data.get("preview") if isinstance(data.get("preview"), dict) else {}
            if (
                payload.get("status") == "error"
                and data.get("adoption_status") in {"BLOCKED", "BLOCKED_INVALID_MANIFEST"}
                and data.get("stage") == "bootstrap_preview"
                and data.get("no_writes") is True
                and data.get("retryable") is False
                and preview.get("operation_count") == 0
                and preview.get("changed_paths") == []
            ):
                return {
                    "status": "resolved",
                    "reason_code": ReasonCode.NO_REACHABLE_CHANGE.value,
                    "reason": "The GH-021 initial-adoption Preview was explicitly blocked before target writes; the terminal result and empty mutation journal prove no reachable change.",
                    "resolution": "no_target_mutation",
                    "close_reason": "not_planned",
                    "evidence": {
                        "source_commit": source_commit,
                        "adoption_status": data.get("adoption_status"),
                        "error_code": data.get("error_code"),
                        "error_category": data.get("error_category"),
                        "no_writes": True,
                        "writes_performed": False,
                        "mutation_count": 0,
                        "preview_operation_count": 0,
                        "changed_paths_count": 0,
                        "read_only_observation": "GH-021 bootstrap.adoption operation=preview; adoption_status=BLOCKED; no_writes=true; writes_performed=false; operations=0; changed_paths=0; no mutation evidence",
                    },
                    "retry_authorized": False,
                }

    if (
        operation == "bootstrap.adoption"
        and params.get("operation") == "preview"
        and data.get("adoption_status") == "PREVIEW_FAILED"
        and data.get("stage") == "bootstrap_preview"
        and data.get("retryable") is False
        and data.get("writes_performed") is False
        and not evidence
    ):
        try:
            mutation_count = int(record.get("mutation_count", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            mutation_count = -1
        if mutation_count == 0 and not record.get("mutation_evidence_sha256"):
            return {
                "status": "resolved",
                "reason_code": ReasonCode.NO_REACHABLE_CHANGE.value,
                "reason": "The immutable GH-021 request is Preview-only; the terminal bootstrap_preview failure explicitly reports writes_performed=false and has no mutation evidence.",
                "resolution": "no_target_mutation",
                "close_reason": "completed",
                "evidence": {
                    "mutation_count": 0,
                    "read_only_observation": "GH-021 bootstrap.adoption operation=preview; read-only contract permissions; stage=bootstrap_preview; writes_performed=false; no target mutation evidence",
                },
                "retry_authorized": False,
            }

    if (
        operation == "bootstrap.adoption"
        and data.get("adoption_status") == "BLOCKED_EXISTING_PR_MERGE_CONFLICT"
        and data.get("no_writes") is True
        and data.get("writes_performed") is False
        and isinstance(data.get("plan"), dict)
        and data["plan"].get("operation_count") == 0
        and not evidence
    ):
        return {
            "status": "resolved",
            "reason_code": ReasonCode.NO_REACHABLE_CHANGE.value,
            "reason": "Bootstrap preflight was blocked by an existing PR merge conflict and explicitly reports zero operations and no writes.",
            "resolution": "no_target_mutation",
            "close_reason": "not_planned",
            "evidence": {
                "read_only_observation": "BLOCKED_EXISTING_PR_MERGE_CONFLICT; no_writes=true; writes_performed=false; operation_count=0",
                "destination_base_sha": data.get("destination_base_sha", ""),
            },
            "retry_authorized": False,
        }

    if operation == "workflow.dispatch":
        run_id = data.get("run_id")
        workflow_id = data.get("workflow_id")
        workflow_path = data.get("workflow_path")
        target_ref = data.get("target_ref")
        run_url = data.get("run_url")
        if run_id is None:
            if (
                record.get("request_id") != request_id
                or record.get("repository") != repository
                or record.get("operation") != "workflow.dispatch"
                or payload.get("request_id", request_id) != request_id
                or payload.get("repository", repository) != repository
                or payload.get("operation", "workflow.dispatch") != "workflow.dispatch"
            ):
                return _unresolved(reason_code, "Dispatch admission record or any present terminal-result identity field conflicts with the immutable request.")
            return _diagnose_workflow_dispatch_without_run_id(
                request, record, payload, data, read_public, repository, owner, name, request_id, params,
            )
        if (
            type(run_id) is not int or run_id <= 0
            or type(workflow_id) is not int or workflow_id <= 0
            or not isinstance(workflow_path, str)
            or not workflow_path.startswith(".github/workflows/")
            or not workflow_path.endswith((".yml", ".yaml"))
            or not isinstance(target_ref, str) or not target_ref
            or data.get("request_id") != request_id
            or payload.get("request_id") != request_id
            or payload.get("repository") != repository
            or payload.get("operation") != "workflow.dispatch"
            or not isinstance(run_url, str)
        ):
            return _unresolved(reason_code, "Workflow dispatch result lacks an exact request-bound target run identity.")
        parsed_run_url = urllib.parse.urlsplit(run_url)
        expected_run_path = f"/{owner}/{name}/actions/runs/{run_id}"
        if (
            parsed_run_url.scheme != "https"
            or parsed_run_url.hostname != "github.com"
            or parsed_run_url.path != expected_run_path
            or parsed_run_url.query
            or parsed_run_url.fragment
        ):
            return _unresolved(reason_code, "Workflow dispatch run URL does not match the immutable target repository and run ID.")
    elif operation == "rest.pull_requests.update_branch":
        pull_number = params.get("pull_number")
        expected_path = f"/repos/{repository}/pulls/{pull_number}/update-branch"
        exact_mutation = (
            type(pull_number) is int and pull_number > 0
            and len(evidence) == 1
            and evidence[0].get("method") == "PUT"
            and str(evidence[0].get("path") or "").lstrip("/") == expected_path.lstrip("/")
        )
        if (
            exact_mutation
            and evidence[0].get("http_status") == 422
            and evidence[0].get("accepted") is False
            and evidence[0].get("outcome") == "rejected"
            and evidence[0].get("retry_safe") is True
            and isinstance(data.get("errors"), list)
            and any(isinstance(error, dict) and error.get("code") == "UPDATE_REJECTED" for error in data["errors"])
        ):
            return {
                "status": "resolved",
                "reason_code": ReasonCode.NO_REACHABLE_CHANGE.value,
                "reason": "GitHub rejected the exact update-branch request with HTTP 422 before applying it; the terminal mutation evidence proves no branch update occurred.",
                "resolution": "no_reachable_change",
                "close_reason": "not_planned",
                "evidence": {
                    "read_only_observation": "UPDATE_REJECTED HTTP 422; accepted=false; outcome=rejected; retry_safe=true",
                    "pull_number": pull_number,
                    "github_http_status": 422,
                },
                "retry_authorized": False,
            }
        if (
            exact_mutation
            and evidence[0].get("http_status") == 202
            and evidence[0].get("accepted") is True
            and evidence[0].get("outcome") == "accepted"
            and evidence[0].get("retry_safe") is False
        ):
            update_branch_accepted = True
        else:
            return _unresolved(reason_code, "Update-branch mutation evidence is neither an exact accepted HTTP 202 nor a proven GitHub 422 rejection.")

    if operation == "rest.releases.create":
        if not (
            isinstance(params.get("tag_name"), str) and params.get("tag_name")
            and params.get("name") == params.get("tag_name")
            and isinstance(params.get("body"), str)
            and type(params.get("prerelease")) is bool
            and type(params.get("draft", True)) is bool
            and type(data.get("id")) is int and data["id"] > 0
            and isinstance(data.get("target_sha"), str)
            and re.fullmatch(r"[0-9a-f]{40}", data["target_sha"])
        ):
            return _unresolved(ReasonCode.SEMANTIC_READBACK_UNVERIFIED.value, "Release creation result lacks the exact tag and target identity.")
    elif operation == "rest.request":
        method = str(params.get("method") or "").upper()
        path = str(params.get("path") or "")
        body = params.get("body")
        if method == "PUT" and path == "/immutable-releases" and body is None:
            pass
        elif method == "PATCH" and path.startswith("/issues/"):
            issue_number = path.removeprefix("/issues/")
            allowed_fields = {"state", "state_reason", "labels"}
            labels = body.get("labels") if isinstance(body, dict) else None
            if (
                not issue_number.isdigit()
                or issue_number.startswith("0")
                or not isinstance(body, dict)
                or not body
                or set(body) - allowed_fields
                or body.get("state") != "closed"
                or body.get("state_reason") not in {"completed", "not_planned"}
                or ("labels" in body and (
                    not isinstance(labels, list)
                    or any(not isinstance(label, str) or not label.strip() for label in labels)
                    or len(labels) != len(set(labels))
                ))
            ):
                return _unresolved(reason_code, "Issue update postcondition is outside the registered state, close-reason, and label verifier contract.")
        else:
            return _unresolved(reason_code, "No registered read-only verifier exists for this REST request.")
    elif operation == "rest.refs.delete":
        ref = str(params.get("ref") or "")
        expected_sha = str(params.get("expected_sha") or "")
        expected_default_sha = str(params.get("expected_default_branch_sha") or "")
        if (
            not ref.startswith("heads/") or ref == "heads/"
            or not re.fullmatch(r"[0-9a-f]{40}", expected_sha)
            or not re.fullmatch(r"[0-9a-f]{40}", expected_default_sha)
        ):
            return _unresolved(reason_code, "Branch deletion request lacks exact ref/default-SHA evidence.")
    elif operation == "workflow.dispatch":
        # The exact run identity was validated above; verify its public target read-back below.
        pass
    elif operation == "rest.pull_requests.update_branch":
        if not update_branch_accepted:
            return _unresolved(reason_code, "Accepted update-branch evidence was not established.")
    elif operation == "bootstrap.adoption":
        if not (
            data.get("adoption_status") == "PARTIAL"
            and isinstance(data.get("destination_base_sha"), str)
            and re.fullmatch(r"[0-9a-f]{40}", data["destination_base_sha"])
            and evidence
            and all(
                item.get("method") == "POST"
                and str(item.get("path") or "").rstrip("/").endswith("/git/blobs")
                and item.get("accepted") is True
                for item in evidence
            )
        ):
            return _unresolved(reason_code, "Bootstrap result is not the registered blob-only partial-write case.")
    else:
        return _unresolved(reason_code, "No registered operation-specific read-only verifier exists; owner reconciliation remains required.")

    # Do not probe a private or unidentifiable target from the public Gateway inbox.
    status, metadata = read_public(repository, f"/repos/{owner}/{name}")
    if status != 200 or not isinstance(metadata, dict) or metadata.get("private") is not False:
        return _unresolved(reason_code, "Target visibility or repository metadata could not be verified as public; no target read was attempted.")

    if operation == "rest.releases.create":
        return _diagnose_release_create(repository, owner, name, params, data, read_public, reason_code)

    if operation == "rest.pull_requests.update_branch":
        return _verify_update_branch_postcondition(
            repository, owner, name, int(params["pull_number"]), str(params.get("expected_head_sha") or ""),
            evidence, read_public, reason_code,
        )

    if operation == "workflow.dispatch":
        run_id = data["run_id"]
        workflow_id = data["workflow_id"]
        workflow_path = data["workflow_path"]
        target_ref = data["target_ref"]
        run_status, run = read_public(repository, f"/repos/{owner}/{name}/actions/runs/{run_id}")
        if run_status != 200 or not isinstance(run, dict):
            return _unresolved(
                ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value,
                "The exact target Actions run could not be read with the scoped Actions:read credential.",
                {"exact_run_inventory": {"run_id": run_id, "http_status": run_status}},
            )
        observed_name = str(run.get("name") or run.get("display_title") or "")
        if not (
            run.get("id") == run_id
            and run.get("workflow_id") == workflow_id
            and run.get("path") == workflow_path
            and run.get("event") == "workflow_dispatch"
            and run.get("head_branch") == target_ref
            and request_id in observed_name
        ):
            return _unresolved(
                ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value,
                "The target Actions run inventory does not match the exact dispatched request, workflow, ref, and run ID.",
                {"exact_run_inventory": {
                    "run_id": run.get("id"),
                    "workflow_id": run.get("workflow_id"),
                    "workflow_path": run.get("path"),
                    "event": run.get("event"),
                    "head_branch": run.get("head_branch"),
                    "name": observed_name[:300],
                }},
            )
        run_evidence = {
            "run_id": run_id,
            "run_url": str(data.get("run_url") or ""),
            "workflow_id": workflow_id,
            "workflow_path": workflow_path,
            "request_id": request_id,
            "event": run.get("event"),
            "head_branch": run.get("head_branch"),
            "status": run.get("status"),
            "conclusion": run.get("conclusion"),
            "exact_run_inventory": f"{run_id}:{workflow_id}:{workflow_path}:{run.get('status')}:{run.get('conclusion')}",
        }
        # Exact identity correlation is the Gateway delivery postcondition.
        # Target execution may still be queued/running or may later fail/cancel;
        # those outcomes belong to the target repository and never delay Gateway closure.
        return {
            "status": "resolved",
            "reason_code": ReasonCode.DISPATCH_CONFIRMED.value,
            "reason": "The exact target workflow run is correlated; Gateway delivery is complete. Target execution status is observational only.",
            "resolution": "dispatch_confirmed",
            "close_reason": "completed",
            "evidence": run_evidence,
            "retry_authorized": False,
        }

    if operation == "rest.request":
        method = str(params.get("method") or "").upper()
        path = str(params.get("path") or "")
        body = params.get("body")
        if method == "PUT" and path == "/immutable-releases":
            read_status, state = read_public(repository, f"/repos/{owner}/{name}/immutable-releases")
            if read_status == 200 and isinstance(state, dict) and state.get("enabled") is True:
                return {
                    "status": "resolved", "reason_code": ReasonCode.SEMANTIC_POSTCONDITION_VERIFIED.value,
                    "reason": "The exact immutable-release postcondition is present on the public target.",
                    "resolution": "semantic_postcondition_verified", "close_reason": "completed",
                    "evidence": {"readback_path": "/immutable-releases", "verified_fields": ["enabled"], "enabled": True},
                    "retry_authorized": False,
                }
            if read_status == 200 and isinstance(state, dict) and state.get("enabled") is False:
                return {
                    "status": "resolved", "reason_code": ReasonCode.NO_REACHABLE_CHANGE.value,
                    "reason": "The exact immutable-release read-back proves the requested setting is not enabled; no requested postcondition is present and no replay is authorized.",
                    "resolution": "no_reachable_change", "close_reason": "not_planned",
                    "evidence": {"readback_path": "/immutable-releases", "verified_fields": ["enabled"], "enabled": False},
                    "retry_authorized": False,
                }
            return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "The immutable-release endpoint did not return a complete enabled boolean; semantic reconciliation remains unresolved.")
        if method == "PATCH" and path.startswith("/issues/"):
            issue_number = path.removeprefix("/issues/")
            issue_path = f"/repos/{owner}/{name}/issues/{issue_number}"
            read_status, issue = read_public(repository, issue_path)
            if read_status != 200 or not isinstance(issue, dict):
                return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "Issue update read-back is unavailable; mutation outcome remains unresolved.")
            expected_labels = set(body.get("labels", [])) if "labels" in body else None
            labels_value = issue.get("labels")
            if expected_labels is not None and (
                not isinstance(labels_value, list)
                or any(not isinstance(item, dict) or not isinstance(item.get("name"), str) for item in labels_value)
            ):
                return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "Issue update read-back omitted a complete label list.")
            actual_labels = {
                item.get("name")
                for item in (labels_value if isinstance(labels_value, list) else [])
                if isinstance(item, dict) and isinstance(item.get("name"), str)
            }
            state_matches = issue.get("state") == body["state"]
            reason_matches = issue.get("state_reason") == body["state_reason"]
            labels_match = expected_labels is None or actual_labels == expected_labels
            if not (state_matches and reason_matches and labels_match):
                return _unresolved(
                    reason_code,
                    "Issue update read-back does not match the requested state, close reason, and label set.",
                )
            verified_fields = ["state", "state_reason"]
            if expected_labels is not None:
                verified_fields.append("labels")
            return {
                "status": "resolved",
                "reason_code": ReasonCode.SEMANTIC_POSTCONDITION_VERIFIED.value,
                "reason": "The exact issue GET read-back matches every supported requested postcondition.",
                "resolution": "semantic_postcondition_verified",
                "close_reason": "completed",
                "evidence": {
                    "readback_path": issue_path,
                    "verified_fields": verified_fields,
                    "state": body["state"],
                    "state_reason": body["state_reason"],
                    "labels": sorted(expected_labels) if expected_labels is not None else None,
                },
                "retry_authorized": False,
            }

    if operation == "rest.refs.delete":
        default_branch = metadata.get("default_branch")
        if not isinstance(default_branch, str) or not default_branch:
            return _unresolved(reason_code, "Public target metadata omitted its default branch.")
        default_status, default_ref = read_public(repository, f"/repos/{owner}/{name}/git/ref/heads/{urllib.parse.quote(default_branch, safe='/')}")
        default_object = default_ref.get("object") if isinstance(default_ref, dict) else None
        observed_default_sha = default_object.get("sha") if isinstance(default_object, dict) else None
        if default_status != 200 or observed_default_sha != expected_default_sha:
            return _unresolved(reason_code, "Default branch SHA moved or could not be verified; no deletion outcome is inferred.")
        branch = ref[len("heads/"):]
        if branch == default_branch:
            return _unresolved(reason_code, "The requested ref is the default branch; reconciliation cannot resolve a prohibited deletion.")
        branch_status, branch_ref = read_public(repository, f"/repos/{owner}/{name}/git/ref/heads/{urllib.parse.quote(branch, safe='/')}")
        if branch_status == 404:
            return {
                "status": "resolved", "reason_code": ReasonCode.SEMANTIC_POSTCONDITION_VERIFIED.value,
                "reason": "The exact branch ref is absent and the pinned default branch SHA is unchanged.",
                "resolution": "semantic_postcondition_verified", "close_reason": "completed",
                "evidence": {"readback_path": f"/git/ref/{ref}", "verified_fields": ["deleted"], "default_branch_sha": observed_default_sha},
                "retry_authorized": False,
            }
        branch_object = branch_ref.get("object") if isinstance(branch_ref, dict) else None
        observed_branch_sha = branch_object.get("sha") if isinstance(branch_object, dict) else None
        if branch_status == 200 and observed_branch_sha == expected_sha:
            return {
                "status": "resolved", "reason_code": ReasonCode.NO_REACHABLE_CHANGE.value,
                "reason": "The exact branch ref remains at its pre-request SHA and the pinned default branch SHA is unchanged; no deletion occurred.",
                "resolution": "no_reachable_change", "close_reason": "not_planned",
                "evidence": {"readback_path": f"/git/ref/{ref}", "branch_sha": observed_branch_sha, "default_branch_sha": observed_default_sha},
                "retry_authorized": False,
            }
        return _unresolved(ReasonCode.UNKNOWN_MUTATION_OUTCOME.value, "The branch ref is present at a different SHA or its exact state could not be verified.")

    if operation == "bootstrap.adoption" and params.get("operation") != "template_update_preview":
        default_branch = metadata.get("default_branch")
        if not isinstance(default_branch, str) or not default_branch:
            return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "Default branch metadata is unavailable for blob-only reconciliation.")
        ref_status, default_ref = read_public(repository, f"/repos/{owner}/{name}/git/ref/heads/{urllib.parse.quote(default_branch, safe='/')}")
        default_object = default_ref.get("object") if isinstance(default_ref, dict) else None
        observed_sha = default_object.get("sha") if isinstance(default_object, dict) else None
        expected_sha = data["destination_base_sha"]
        if ref_status == 200 and observed_sha == expected_sha:
            return {
                "status": "resolved", "reason_code": ReasonCode.NO_REACHABLE_CHANGE.value,
                "reason": "All accepted writes were unreachable Git blob objects and the exact default branch still points to the pinned destination base SHA.",
                "resolution": "no_reachable_change", "close_reason": "not_planned",
                "evidence": {"destination_base_sha": expected_sha, "default_branch_sha": observed_sha, "blob_write_count": len(evidence), "reachable_write_count": 0},
                "retry_authorized": False,
            }
        return _unresolved(ReasonCode.REACHABLE_PARTIAL_WRITE.value, "Blob-only writes cannot be classified as unreachable because the exact default branch SHA changed or could not be read.")

    return _unresolved(reason_code, "No registered operation-specific read-only verifier exists; owner reconciliation remains required.")

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


NO_REACHABLE_CHANGE_VERIFIERS: dict[tuple[str, str], frozenset[str]] = {
    # GH-021 is the only verifier with a trusted producer in the executor today.
    # Do not register REST or workflow-dispatch contracts until their read-back
    # producers are implemented and independently bind the journal evidence.
    ("GH-021", "bootstrap.adoption"): frozenset({
        "gh021-blob-only-v1",
        "gh021-no-target-mutation-v1",
        "gh021-v1013-apply-prewrite-v1",
    }),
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


