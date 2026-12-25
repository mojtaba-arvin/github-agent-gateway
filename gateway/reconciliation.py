"""Typed, bounded, read-only reconciliation policy for Gateway request outcomes."""
from __future__ import annotations

import hashlib
import json
import re
import urllib.parse
from enum import Enum
from typing import Any, Callable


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
    RELEASE_RETRY_SAFE = "RELEASE_RETRY_SAFE"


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
    ReasonCode.RELEASE_RETRY_SAFE.value: (
        "request_id", "request_digest", "repository", "operation",
        "tag_name", "target_sha", "tag_object_sha", "workflow_id",
        "workflow_path", "workflow_run_id", "workflow_run_event",
        "workflow_run_status", "workflow_run_conclusion",
        "artifact_count", "release_count", "release_state",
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


def _readback_items(document: object, key: str) -> list[dict[str, Any]] | None:
    if isinstance(document, list):
        items = document
    elif isinstance(document, dict):
        items = document.get(key)
        total = document.get("total_count")
        if type(total) is int and (not isinstance(items, list) or total != len(items)):
            return None
    else:
        return None
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else None


def _diagnose_release_workflow(
    repository: str,
    owner: str,
    name: str,
    request_id: str,
    request_digest: str,
    params: dict[str, Any],
    read_public: Callable[[str, str], tuple[int | None, Any]],
) -> dict[str, Any]:
    """Verify an exact immutable release tag, distribution run, artifact, and release state."""
    tag_name = params.get("tag_name")
    target_sha = params.get("target_sha")
    tag_message = params.get("tag_message")
    workflow_path = params.get("workflow_path")
    artifact_name = params.get("artifact_name")
    if (
        not isinstance(tag_name, str) or not re.fullmatch(r"v?[A-Za-z0-9][A-Za-z0-9._-]{0,127}", tag_name)
        or not isinstance(target_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", target_sha)
        or not isinstance(tag_message, str) or not tag_message.strip()
        or not isinstance(workflow_path, str) or not workflow_path.startswith(".github/workflows/")
        or not workflow_path.endswith((".yml", ".yaml"))
        or not isinstance(artifact_name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", artifact_name)
    ):
        return _unresolved(
            ReasonCode.READBACK_UNAVAILABLE.value,
            "Release request lacks an exact tag, source SHA, annotated message, workflow path, or artifact name.",
        )

    tag_path = f"/repos/{owner}/{name}/git/ref/tags/{urllib.parse.quote(tag_name, safe='')}"
    status, tag_ref = read_public(repository, tag_path)
    tag_object = tag_ref.get("object") if isinstance(tag_ref, dict) else None
    tag_object_sha = tag_object.get("sha") if isinstance(tag_object, dict) else None
    if (
        status != 200 or not isinstance(tag_object, dict) or tag_object.get("type") != "tag"
        or not isinstance(tag_object_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", tag_object_sha)
    ):
        return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "The exact annotated release tag ref could not be read.")
    tag_status, tag_document = read_public(repository, f"/repos/{owner}/{name}/git/tags/{tag_object_sha}")
    tagged_object = tag_document.get("object") if isinstance(tag_document, dict) else None
    if (
        tag_status != 200 or not isinstance(tag_document, dict)
        or tag_document.get("tag") != tag_name or tag_document.get("message") != tag_message
        or not isinstance(tagged_object, dict) or tagged_object.get("type") != "commit"
        or tagged_object.get("sha") != target_sha
    ):
        return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "Annotated tag name, message, or target commit does not match the immutable release request.")
    commit_status, commit_document = read_public(repository, f"/repos/{owner}/{name}/commits/{target_sha}")
    if commit_status != 200 or not isinstance(commit_document, dict) or commit_document.get("sha") != target_sha:
        return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "The exact release source commit could not be verified.")

    workflows_status, workflows_document = read_public(repository, f"/repos/{owner}/{name}/actions/workflows?per_page=100")
    workflows = _readback_items(workflows_document, "workflows")
    if workflows_status != 200 or workflows is None or len(workflows) >= 100:
        return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "The release workflow inventory is incomplete or unavailable.")
    workflow_matches = [
        item for item in workflows
        if item.get("path") == workflow_path and item.get("state") == "active"
        and type(item.get("id")) is int and item.get("id") > 0
    ]
    if len(workflow_matches) != 1:
        return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "The exact release workflow is not uniquely active.")
    workflow_id = workflow_matches[0]["id"]

    runs_path = (
        f"/repos/{owner}/{name}/actions/workflows/{workflow_id}/runs"
        f"?branch={urllib.parse.quote(tag_name, safe='')}&per_page=100"
    )
    runs_status, runs_document = read_public(repository, runs_path)
    runs = _readback_items(runs_document, "workflow_runs")
    if runs_status != 200 or runs is None or len(runs) >= 100:
        return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "The exact release workflow run inventory is incomplete or unavailable.")
    tag_push_runs = []
    exact_dispatch_runs = []
    for item in runs:
        if (
            item.get("workflow_id") != workflow_id or item.get("path") != workflow_path
            or item.get("head_branch") != tag_name or item.get("head_sha") != target_sha
        ):
            continue
        event = item.get("event")
        if event == "push":
            tag_push_runs.append(item)
        elif event == "workflow_dispatch":
            correlation = item.get("display_title") or item.get("name") or ""
            if isinstance(correlation, str) and request_id in correlation and tag_name in correlation:
                exact_dispatch_runs.append(item)
    if params.get("retry_of_issue_number") is not None:
        exact_runs = exact_dispatch_runs if exact_dispatch_runs else tag_push_runs
    else:
        exact_runs = tag_push_runs
    if len(exact_runs) != 1:
        return _unresolved(
            ReasonCode.READBACK_UNAVAILABLE.value,
            "The release workflow inventory does not contain exactly one run bound to the exact tag, source SHA, workflow, and request.",
            {"exact_run_count": len(exact_runs)},
        )
    listed_run = exact_runs[0]
    run_id = listed_run.get("id")
    if type(run_id) is not int or run_id <= 0:
        return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "The exact release workflow run has no valid numeric ID.")
    run_status, run = read_public(repository, f"/repos/{owner}/{name}/actions/runs/{run_id}")
    if (
        run_status != 200 or not isinstance(run, dict)
        or run.get("id") != run_id or run.get("workflow_id") != workflow_id
        or run.get("path") != workflow_path or run.get("head_branch") != tag_name
        or run.get("head_sha") != target_sha or run.get("event") != listed_run.get("event")
    ):
        return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "The exact release workflow run failed identity read-back.")
    if run.get("event") == "workflow_dispatch":
        correlation = run.get("display_title") or run.get("name") or ""
        if not isinstance(correlation, str) or request_id not in correlation or tag_name not in correlation:
            return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "The release workflow dispatch lacks exact request correlation.")

    artifacts_status, artifacts_document = read_public(repository, f"/repos/{owner}/{name}/actions/runs/{run_id}/artifacts?per_page=100")
    artifacts = _readback_items(artifacts_document, "artifacts")
    if artifacts_status != 200 or artifacts is None or len(artifacts) >= 100:
        return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "The exact release workflow artifact inventory is incomplete or unavailable.")
    named_artifacts = [item for item in artifacts if item.get("name") == artifact_name and item.get("expired") is False]

    release_status, release = read_public(repository, f"/repos/{owner}/{name}/releases/tags/{urllib.parse.quote(tag_name, safe='')}")
    if release_status == 200 and isinstance(release, dict):
        if (
            release.get("tag_name") == tag_name and release.get("name") == tag_name
            and release.get("body") == params.get("body") and release.get("draft") is False
            and isinstance(release.get("published_at"), str) and release.get("published_at")
        ):
            return {
                "status": "resolved",
                "reason_code": ReasonCode.SEMANTIC_POSTCONDITION_VERIFIED.value,
                "reason": "The exact release tag is published with the requested immutable metadata.",
                "resolution": "release_published",
                "close_reason": "completed",
                "evidence": {
                    "readback_path": f"/releases/tags/{tag_name}",
                    "verified_fields": ["tag_name", "name", "body", "draft", "published_at"],
                    "tag_name": tag_name, "target_sha": target_sha,
                    "workflow_run_id": run_id, "artifact_count": len(artifacts),
                    "release_count": 1, "release_state": "published",
                },
                "retry_authorized": False,
            }
        return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "An existing release/draft has conflicting or incomplete immutable metadata.")

    if release_status != 404:
        return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "The release-by-tag read-back was unavailable.")
    releases_status, releases_document = read_public(repository, f"/repos/{owner}/{name}/releases?per_page=100")
    releases = _readback_items(releases_document, "releases")
    if releases_status != 200 or releases is None or len(releases) >= 100:
        return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "The release inventory is incomplete; absence of a draft or published release cannot be proven.")
    matching_releases = [item for item in releases if item.get("tag_name") == tag_name]
    if matching_releases:
        return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "A draft or published release already references the tag; retry is withheld.")

    run_state = run.get("status")
    conclusion = run.get("conclusion")
    if (
        run_state == "completed" and conclusion in {"failure", "cancelled", "timed_out"}
        and not artifacts and not named_artifacts
    ):
        return {
            "status": "resolved",
            "reason_code": ReasonCode.RELEASE_RETRY_SAFE.value,
            "reason": "The exact annotated tag and source commit are intact; its only matching distribution run is terminally failed, no artifact exists, and no draft or published release references the tag. A separately submitted request naming this predecessor may safely retry the workflow.",
            "resolution": "release_retry_safe",
            "close_reason": "not_planned",
            "evidence": {
                "tag_name": tag_name, "target_sha": target_sha,
                "tag_object_sha": tag_object_sha, "tag_message": tag_message,
                "workflow_id": workflow_id, "workflow_path": workflow_path,
                "workflow_run_id": run_id, "workflow_run_event": run.get("event"),
                "workflow_run_status": run_state, "workflow_run_conclusion": conclusion,
                "artifact_count": 0, "release_count": 0, "release_state": "absent",
                "readback_paths": [tag_path, f"/git/tags/{tag_object_sha}", f"/commits/{target_sha}",
                    "/actions/workflows?per_page=100", runs_path, f"/actions/runs/{run_id}",
                    f"/actions/runs/{run_id}/artifacts?per_page=100", f"/releases/tags/{tag_name}",
                    "/releases?per_page=100"],
            },
            "retry_authorized": False,
        }
    if run_state == "completed" and conclusion == "success" and len(named_artifacts) == 1 and len(artifacts) == 1:
        return {
            "status": "resolved",
            "reason_code": ReasonCode.RELEASE_RETRY_SAFE.value,
            "reason": "The exact distribution workflow succeeded and produced the declared unexpired artifact, but no draft or published release exists. A separately submitted request naming this predecessor may safely resume publication from that artifact.",
            "resolution": "release_artifact_available",
            "close_reason": "not_planned",
            "evidence": {
                "tag_name": tag_name, "target_sha": target_sha,
                "tag_object_sha": tag_object_sha, "tag_message": tag_message,
                "workflow_id": workflow_id, "workflow_path": workflow_path,
                "workflow_run_id": run_id, "workflow_run_event": run.get("event"),
                "workflow_run_status": run_state, "workflow_run_conclusion": conclusion,
                "artifact_count": 1, "artifact_id": named_artifacts[0].get("id"),
                "artifact_name": artifact_name, "artifact_expired": False,
                "release_count": 0, "release_state": "absent",
                "readback_paths": [tag_path, f"/git/tags/{tag_object_sha}", f"/commits/{target_sha}",
                    "/actions/workflows?per_page=100", runs_path, f"/actions/runs/{run_id}",
                    f"/actions/runs/{run_id}/artifacts?per_page=100", f"/releases/tags/{tag_name}",
                    "/releases?per_page=100"],
            },
            "retry_authorized": False,
        }
    return _unresolved(
        ReasonCode.READBACK_UNAVAILABLE.value,
        "The exact release workflow run is not terminally failed with no artifact, or its successful artifact/release postcondition is incomplete.",
        {"workflow_run_id": run_id, "workflow_run_status": run_state, "workflow_run_conclusion": conclusion,
         "artifact_count": len(artifacts), "release_count": len(matching_releases), "release_state": "absent"},
    )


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
    reason_code = str(record.get("reconciliation_reason_code") or classify_reconciliation_reason(record, result))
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
        "retry_authorized": False,
        "policy": "Gateway request lifecycle is finalized; unresolved outcome is preserved for explicit future inspection; never replay an ambiguous mutation.",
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
    result_source = result if isinstance(result, dict) else record.get("terminal_result_payload")
    payload = _payload(result_source)
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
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

    if operation == "rest.releases.publish_from_workflow":
        return _diagnose_release_workflow(
            repository, owner, name, request_id, request_digest, params, read_public
        )

    if operation == "workflow.dispatch":
        run_id = data.get("run_id")
        workflow_id = data.get("workflow_id")
        workflow_path = data.get("workflow_path")
        target_ref = data.get("target_ref")
        run_url = data.get("run_url")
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

    if operation == "rest.request":
        method = str(params.get("method") or "").upper()
        path = str(params.get("path") or "")
        if not (method == "PUT" and path == "/immutable-releases" and params.get("body") is None):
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
        read_status, readback = read_public(repository, f"/repos/{owner}/{name}/immutable-releases")
        if read_status == 200 and isinstance(readback, dict) and readback.get("enabled") is True:
            return {
                "status": "resolved", "reason_code": ReasonCode.SEMANTIC_POSTCONDITION_VERIFIED.value,
                "reason": "The exact immutable-release postcondition is present on the public target.",
                "resolution": "semantic_postcondition_verified", "close_reason": "completed",
                "evidence": {"readback_path": "/immutable-releases", "verified_fields": ["enabled"], "enabled": True},
                "retry_authorized": False,
            }
        if read_status == 200 and isinstance(readback, dict) and readback.get("enabled") is False:
            return {
                "status": "resolved", "reason_code": ReasonCode.NO_REACHABLE_CHANGE.value,
                "reason": "The exact immutable-release read-back proves the requested setting is not enabled; no requested postcondition is present and no replay is authorized.",
                "resolution": "no_reachable_change", "close_reason": "not_planned",
                "evidence": {"readback_path": "/immutable-releases", "verified_fields": ["enabled"], "enabled": False},
                "retry_authorized": False,
            }
        return _unresolved(ReasonCode.READBACK_UNAVAILABLE.value, "The immutable-release endpoint did not return a complete enabled boolean; semantic reconciliation remains unresolved.")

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

    if operation == "bootstrap.adoption":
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


