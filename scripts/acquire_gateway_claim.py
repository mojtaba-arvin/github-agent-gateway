#!/usr/bin/env python3
"""Acquire durable, atomic Gateway request/idempotency claims using Git tag refs."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = next(
    (parent for parent in Path(__file__).resolve().parents
     if (parent / "gateway" / "mutation_lifecycle.py").is_file()),
    Path(__file__).resolve().parents[1],
)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway.api_contract import release_workflow_idempotency_key, workflow_dispatch_idempotency_key
from gateway.release_retry import ReleaseRetryValidationError, verify_release_retry_predecessor
from gateway.reconciliation import is_verified_no_reachable_change
from gateway.mutation_lifecycle import (
    begin_mutation, finish_mutation, mutation_evidence_scope,
    mutation_evidence_summary, record_readback,
)

MUTATION_EVIDENCE: list[dict] = []


class GitHubAPIError(Exception):
    def __init__(self, status: int | None):
        self.status = status
        super().__init__(f"github_api_status={status}")


class ClaimError(Exception):
    pass


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def claim_tag_name(kind: str, key: str) -> str:
    if kind not in {"request", "idempotency", "bootstrap-retry"}:
        raise ClaimError("CLAIM_KIND_INVALID")
    return f"gateway-claims-{kind}-{sha256_text(key)}"


def parse_claim_message(message: str) -> dict[str, str]:
    lines = message.splitlines()
    if not lines or lines[0] != "gateway-claim:v1":
        return {}
    values: dict[str, str] = {}
    for line in lines[1:]:
        key, separator, value = line.partition("=")
        if separator:
            values[key] = value
    return values


def format_claim_message(kind: str, key: str, metadata: dict[str, str]) -> str:
    values = {"kind": kind, "key_sha256": sha256_text(key), **metadata}
    return "gateway-claim:v1\n" + "\n".join(
        f"{field}={values[field]}" for field in sorted(values)
    )


def same_claim_owner(existing: dict[str, str], expected: dict[str, str]) -> bool:
    fields = (
        "kind", "key_sha256", "issue_number", "request_id_sha256",
        "target_repository", "operation", "request_digest",
    )
    return bool(existing) and all(existing.get(field) == expected.get(field) for field in fields)


def api_request(token: str, repository: str, method: str, path: str, payload: dict | None = None):
    owner, name = repository.split("/", 1)
    url = f"https://api.github.com/repos/{urllib.parse.quote(owner)}/{urllib.parse.quote(name)}{path}"
    body = None if payload is None else json.dumps(payload, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        },
    )
    started = time.monotonic()
    with mutation_evidence_scope(MUTATION_EVIDENCE, client_family="atomic_claim_controller"):
        mutation = begin_mutation(method, path, payload, client_family="atomic_claim_controller")
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                raw = response.read()
                finish_mutation(mutation, status=response.status, response=raw,
                                elapsed_ms=int((time.monotonic() - started) * 1000))
                if mutation is None:
                    record_readback(method, path, status=response.status, response=raw, related_to=("/git/refs" if method == "GET" and path.startswith("/git/ref/tags/") else "/git/commits" if method == "GET" and path.startswith("/git/commits/") else None))
                try:
                    document = json.loads(raw.decode("utf-8")) if raw else {}
                except (UnicodeDecodeError, json.JSONDecodeError) as error:
                    finish_mutation(mutation, status=response.status, response=raw,
                                    elapsed_ms=int((time.monotonic() - started) * 1000),
                                    error=error, response_unreadable=True)
                    raise GitHubAPIError(response.status) from error
                return response.status, document
        except urllib.error.HTTPError as error:
            raw = error.read()
            finish_mutation(mutation, status=error.code, response=raw,
                            elapsed_ms=int((time.monotonic() - started) * 1000), error=error)
            if mutation is None:
                record_readback(method, path, status=error.code, response=raw, error=error, related_to=("/git/refs" if method == "GET" and path.startswith("/git/ref/tags/") else "/git/commits" if method == "GET" and path.startswith("/git/commits/") else None))
            raise GitHubAPIError(error.code) from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            finish_mutation(mutation, status=None, response=None,
                            elapsed_ms=int((time.monotonic() - started) * 1000), error=error)
            if mutation is None:
                record_readback(method, path, status=None, error=error, related_to=("/git/refs" if method == "GET" and path.startswith("/git/ref/tags/") else "/git/commits" if method == "GET" and path.startswith("/git/commits/") else None))
            raise GitHubAPIError(None) from error


def resolve_existing_claim(api, tag_name: str, expected_metadata: dict[str, str]) -> dict:
    try:
        _, ref_data = api('GET', f'/git/ref/tags/{tag_name}')
    except GitHubAPIError as error:
        if error.status == 404:
            raise ClaimError('CLAIM_REF_NOT_FOUND') from error
        raise ClaimError('CLAIM_READBACK_AMBIGUOUS') from error
    object_data = ref_data.get('object') or {}
    commit_sha = object_data.get('sha')
    if object_data.get('type') != 'commit' or not isinstance(commit_sha, str):
        raise ClaimError('CLAIM_READBACK_INVALID')
    try:
        _, commit_data = api('GET', '/git/commits/' + commit_sha)
    except GitHubAPIError as error:
        raise ClaimError('CLAIM_READBACK_AMBIGUOUS') from error
    existing = parse_claim_message(str(commit_data.get('message', '')))
    if same_claim_owner(existing, expected_metadata):
        return {
            'ref': f'refs/tags/{tag_name}',
            'commit_sha': commit_sha,
            'recovered_after_ambiguous_create': True,
        }
    raise ClaimError('CLAIM_ALREADY_HELD')



def _parse_gateway_result_comment(comment: dict) -> dict | None:
    body = comment.get("body") if isinstance(comment, dict) else None
    if not isinstance(body, str) or not body.startswith("gateway-result:v1\n"):
        return None
    match = re.search(r"JSON result:\s*```json\s*(\{.*\})\s*```", body, re.DOTALL)
    if match is None:
        return None
    try:
        value = json.loads(match.group(1))
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _parse_gateway_comment(comment: dict, marker: str) -> dict | None:
    body = comment.get("body") if isinstance(comment, dict) else None
    if not isinstance(body, str) or not body.startswith(marker + "\n"):
        return None
    try:
        value = json.loads(body.split("\n", 1)[1])
    except (IndexError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def load_bootstrap_apply_retry_predecessor(
    api,
    issue_number: int,
    target_repository: str,
    request: dict,
) -> dict:
    """Authorize one exact retry only after a trusted no-target-mutation receipt."""
    if type(issue_number) is not int or issue_number <= 0:
        raise ClaimError("BOOTSTRAP_RETRY_PREDECESSOR_NOT_AUTHORIZED")
    try:
        _, issue = api("GET", f"/issues/{issue_number}")
        _, comments = api("GET", f"/issues/{issue_number}/comments?per_page=100")
        if (
            not isinstance(issue, dict)
            or issue.get("state") != "closed"
            or not isinstance(comments, list)
            or len(comments) >= 100
        ):
            raise ClaimError("BOOTSTRAP_RETRY_PREDECESSOR_NOT_AUTHORIZED")
        predecessor_request = parse_request_body(str(issue.get("body") or ""))
        predecessor_params = predecessor_request.get("params") or {}
        current_params = request.get("params") or {}
        if (
            predecessor_request.get("operation") != "bootstrap.adoption"
            or request.get("operation") != "bootstrap.adoption"
            or predecessor_params.get("operation") != "template_update_apply"
            or current_params.get("operation") != "template_update_apply"
            or (predecessor_request.get("target") or {}).get("repository") != target_repository
            or (request.get("target") or {}).get("repository") != target_repository
            or predecessor_params.get("source_commit") != current_params.get("source_commit")
            or predecessor_params.get("destination_base_sha") != current_params.get("destination_base_sha")
            or predecessor_params.get("plan_digest") != current_params.get("plan_digest")
            or predecessor_params.get("idempotency_key") != current_params.get("idempotency_key")
            or predecessor_params.get("retry_of_issue_number") is not None
            or current_params.get("retry_of_issue_number") != issue_number
            or issue.get("number") != issue_number
        ):
            raise ClaimError("BOOTSTRAP_RETRY_PREDECESSOR_NOT_AUTHORIZED")

        result_documents = []
        reconciliation_documents = []
        queue_documents = []
        for comment in comments:
            author = (comment.get("user") or {}).get("login") if isinstance(comment, dict) else None
            if author != "mojtaba-repository-automation[bot]":
                continue
            result = _parse_gateway_result_comment(comment)
            if result is not None:
                result_documents.append(result)
            reconciliation = _parse_gateway_comment(comment, "gateway-reconciliation:v1")
            if reconciliation is not None:
                reconciliation_documents.append(reconciliation)
            queue = _parse_gateway_comment(comment, "gateway-queue:v1")
            if queue is not None:
                queue_documents.append(queue)
        if not result_documents or not reconciliation_documents or not queue_documents:
            raise ClaimError("BOOTSTRAP_RETRY_PREDECESSOR_NOT_AUTHORIZED")
        result_comment = result_documents[-1]
        reconciliation = reconciliation_documents[-1]
        queue = queue_documents[-1]
        result_data = result_comment.get("data") if isinstance(result_comment.get("data"), dict) else {}
        evidence = reconciliation.get("evidence") if isinstance(reconciliation.get("evidence"), dict) else {}
        proof = evidence.get("reconciliation_proof") or result_data.get("reconciliation")
        legacy_prewrite_failure = (
            result_comment.get("status") == "partial"
            and result_data.get("adoption_status") == "PARTIAL"
            and result_data.get("error_code") == "BOOTSTRAP_UNEXPECTED_EXCEPTION"
            and result_data.get("stage") == "template_update_apply"
            and "ValueError: not enough values to unpack (expected 3, got 2)" in str(result_data.get("summary") or "")
            and result_data.get("source_commit") == "876d8c1164c120be2a3c0fba8c6c67045ab32bc2"
        )
        verified_no_write_failure = (
            result_comment.get("status") == "error"
            and result_data.get("adoption_status") == "FAILED_NO_TARGET_MUTATION"
            and result_data.get("no_writes") is True
            and result_data.get("writes_performed") is False
            and result_data.get("retry_authorized") is True
        )
        if (
            result_comment.get("status") not in {"error", "partial"}
            or result_comment.get("capability_id") != "GH-021"
            or result_comment.get("operation") != "bootstrap.adoption"
            or result_comment.get("repository") != target_repository
            or result_comment.get("request_id") != predecessor_request.get("request_id")
            or queue.get("request_id") != result_comment.get("request_id")
            or queue.get("request_digest") != result_comment.get("request_digest")
            or queue.get("repository") != target_repository
            or queue.get("operation") != "bootstrap.adoption"
            or queue.get("idempotency_key") != current_params.get("idempotency_key")
            or not (legacy_prewrite_failure or verified_no_write_failure)
            or result_data.get("source_commit") != current_params.get("source_commit")
            or result_data.get("destination_base_sha") != current_params.get("destination_base_sha")
            or result_data.get("plan_digest") != current_params.get("plan_digest")
            or result_data.get("idempotency_key") != current_params.get("idempotency_key")
            or reconciliation.get("status") != "resolved"
            or reconciliation.get("reason_code") != "NO_REACHABLE_CHANGE"
            or reconciliation.get("resolution") != "no_target_mutation"
            or reconciliation.get("retry_authorized") is not True
            or reconciliation.get("evidence_complete") is not True
            or reconciliation.get("issue_number") != issue_number
            or reconciliation.get("repository") != target_repository
            or reconciliation.get("operation") != "bootstrap.adoption"
            or reconciliation.get("request_id") != result_comment.get("request_id")
            or reconciliation.get("request_digest") != result_comment.get("request_digest")
            or evidence.get("target_mutation_count") != 0
            or evidence.get("default_branch_readback_sha") != current_params.get("destination_base_sha")
            or not isinstance(proof, dict)
            or proof.get("retry_authorized") is not True
            or not is_verified_no_reachable_change("GH-021", "bootstrap.adoption", {"reconciliation": proof})
        ):
            raise ClaimError("BOOTSTRAP_RETRY_PREDECESSOR_NOT_AUTHORIZED")
        return {
            "issue_number": issue_number,
            "request_id": str(result_comment.get("request_id") or ""),
            "request_digest": str(result_comment.get("request_digest") or ""),
            "source_commit": current_params.get("source_commit"),
            "destination_base_sha": current_params.get("destination_base_sha"),
            "plan_digest": current_params.get("plan_digest"),
            "idempotency_key": current_params.get("idempotency_key"),
        }
    except (GitHubAPIError, KeyError, TypeError, ValueError, IndexError) as error:
        raise ClaimError("BOOTSTRAP_RETRY_PREDECESSOR_NOT_AUTHORIZED") from error


def load_release_retry_predecessor(api, issue_number: int, target_repository: str, idempotency_key: str) -> dict:
    if type(issue_number) is not int or issue_number <= 0:
        raise ClaimError("RELEASE_RETRY_PREDECESSOR_NOT_AUTHORIZED")
    try:
        _, issue = api("GET", f"/issues/{issue_number}")
        _, comments = api("GET", f"/issues/{issue_number}/comments?per_page=100")
        if not isinstance(comments, list) or len(comments) >= 100:
            raise ClaimError("RELEASE_RETRY_PREDECESSOR_NOT_AUTHORIZED")
        return verify_release_retry_predecessor(
            issue,
            comments,
            expected_issue_number=issue_number,
            expected_repository=target_repository,
            expected_idempotency_key=idempotency_key,
        )
    except (GitHubAPIError, ReleaseRetryValidationError, KeyError, TypeError, ValueError) as error:
        raise ClaimError("RELEASE_RETRY_PREDECESSOR_NOT_AUTHORIZED") from error


def reuse_idempotency_claim(api, *, key: str, target_repository: str, operation: str, predecessor: dict) -> dict:
    expected_metadata = {
        "kind": "idempotency",
        "key_sha256": sha256_text(key),
        "issue_number": str(predecessor["issue_number"]),
        "request_id_sha256": sha256_text(str(predecessor["request_id"])),
        "target_repository": target_repository,
        "operation": operation,
        "request_digest": str(predecessor["request_digest"]),
    }
    try:
        existing = resolve_existing_claim(api, claim_tag_name("idempotency", key), expected_metadata)
    except ClaimError as error:
        if str(error) == "CLAIM_REF_NOT_FOUND":
            raise ClaimError("RELEASE_RETRY_IDEMPOTENCY_CLAIM_MISSING") from error
        if str(error) == "CLAIM_ALREADY_HELD":
            raise ClaimError("RELEASE_RETRY_IDEMPOTENCY_CLAIM_MISMATCH") from error
        raise
    existing["recovered_after_ambiguous_create"] = False
    existing["reused_existing_tombstone"] = True
    existing["predecessor_issue_number"] = str(predecessor["issue_number"])
    existing["verified"] = True
    return existing


def acquire_claim(api, *, kind: str, key: str, metadata: dict[str, str], main_sha: str, tree_sha: str) -> dict:
    tag_name = claim_tag_name(kind, key)
    message = format_claim_message(kind, key, metadata)
    try:
        status, commit_data = api(
            "POST",
            "/git/commits",
            {"message": message, "tree": tree_sha, "parents": [main_sha]},
        )
    except GitHubAPIError as error:
        raise ClaimError("CLAIM_COMMIT_CREATE_FAILED") from error
    if status not in {200, 201} or not isinstance(commit_data.get("sha"), str):
        raise ClaimError("CLAIM_COMMIT_CREATE_FAILED")
    _, commit_readback = api("GET", f"/git/commits/{commit_data['sha']}")
    if (commit_readback.get("message") != message
            or (commit_readback.get("tree") or {}).get("sha") != tree_sha
            or not any((parent or {}).get("sha") == main_sha for parent in commit_readback.get("parents", []))):
        raise ClaimError("CLAIM_COMMIT_READBACK_MISMATCH")

    ref_payload = {"ref": f"refs/tags/{tag_name}", "sha": commit_data["sha"]}
    try:
        status, _ = api("POST", "/git/refs", ref_payload)
        if status not in {200, 201}:
            raise GitHubAPIError(status)
        verified = resolve_existing_claim(api, tag_name, {
            **metadata, "kind": kind, "key_sha256": sha256_text(key),
        })
        if verified.get("commit_sha") != commit_data["sha"]:
            raise ClaimError("CLAIM_REF_READBACK_MISMATCH")
        return {
            "ref": ref_payload["ref"],
            "commit_sha": commit_data["sha"],
            "recovered_after_ambiguous_create": False,
            "verified": True,
        }
    except GitHubAPIError as error:
        if error.status in {409, 422} or error.status is None or error.status >= 500:
            expected = {**metadata, 'kind': kind, 'key_sha256': sha256_text(key)}
            last_observation = 'CLAIM_READBACK_AMBIGUOUS'
            for attempt in range(3):
                try:
                    return resolve_existing_claim(api, tag_name, expected)
                except ClaimError as read_error:
                    last_observation = str(read_error)
                    if last_observation not in {'CLAIM_REF_NOT_FOUND', 'CLAIM_READBACK_AMBIGUOUS'}:
                        raise
                    if attempt < 2:
                        time.sleep(0.1 * (attempt + 1))
            # Retrying the identical create-only ref is safe only after repeated exact-ref 404s.
            if last_observation == 'CLAIM_REF_NOT_FOUND':
                try:
                    retry_status, _ = api('POST', '/git/refs', ref_payload)
                    if retry_status not in {200, 201}:
                        raise GitHubAPIError(retry_status)
                except GitHubAPIError as retry_error:
                    if retry_error.status not in {409, 422} and retry_error.status is not None and retry_error.status < 500:
                        raise ClaimError('CLAIM_REF_CREATE_DENIED') from retry_error
                for attempt in range(3):
                    try:
                        recovered = resolve_existing_claim(api, tag_name, expected)
                        recovered['recovered_after_ambiguous_create'] = True
                        return recovered
                    except ClaimError as read_error:
                        if str(read_error) not in {'CLAIM_REF_NOT_FOUND', 'CLAIM_READBACK_AMBIGUOUS'}:
                            raise
                        if attempt < 2:
                            time.sleep(0.1 * (attempt + 1))
            raise ClaimError('CLAIM_READBACK_AMBIGUOUS') from error
        raise ClaimError('CLAIM_REF_CREATE_DENIED') from error



def should_claim_idempotency(request: dict) -> bool:
    operation = request.get("operation")
    params = request.get("params") or {}
    bootstrap_apply = (
        operation in {"bootstrap.adoption", "bootstrap.self_adoption"}
        and params.get("operation") in {"apply", "template_update_apply"}
        and isinstance(params.get("idempotency_key"), str)
        and bool(params.get("idempotency_key"))
    )
    # Every workflow.dispatch receives an atomic claim. Without an explicit key,
    # the claim is derived from target repository + workflow + ref + inputs.
    return bootstrap_apply or operation in {"workflow.dispatch", "rest.releases.publish_bundle", "rest.releases.publish_from_workflow"}


def parse_request_body(body: str) -> dict:
    if not body.startswith("gateway-request:v1\n"):
        raise ClaimError("CLAIM_REQUEST_MARKER_INVALID")
    try:
        request = json.loads(body.split("\n", 1)[1])
    except (IndexError, json.JSONDecodeError) as error:
        raise ClaimError("CLAIM_REQUEST_JSON_INVALID") from error
    if not isinstance(request, dict):
        raise ClaimError("CLAIM_REQUEST_JSON_INVALID")
    return request


def claim_failure_outputs(error_code: str) -> dict[str, str]:
    if error_code == "RELEASE_RETRY_PREDECESSOR_NOT_AUTHORIZED":
        return {
            "error_category": "EXECUTOR_REJECTED",
            "error_summary": "The closed predecessor has no trusted safe-to-retry release receipt; no target mutation was attempted.",
        }
    if error_code == "BOOTSTRAP_RETRY_PREDECESSOR_NOT_AUTHORIZED":
        return {
            "error_category": "EXECUTOR_REJECTED",
            "error_summary": "The closed Bootstrap Apply predecessor lacks an exact trusted no-target-mutation receipt; no target mutation was attempted.",
        }
    if error_code in {"RELEASE_RETRY_IDEMPOTENCY_CLAIM_MISSING", "RELEASE_RETRY_IDEMPOTENCY_CLAIM_MISMATCH"}:
        return {
            "error_category": "DUPLICATE_IDEMPOTENCY_KEY",
            "error_summary": "The predecessor's existing semantic idempotency tombstone could not be verified; no target mutation was attempted.",
        }
    if error_code == "BOOTSTRAP_RETRY_ALREADY_USED":
        return {
            "error_category": "DUPLICATE_IDEMPOTENCY_KEY",
            "error_summary": "The predecessor single authorized Bootstrap Apply retry was already claimed; no target mutation was attempted.",
        }
    if error_code == "DUPLICATE_IDEMPOTENCY_KEY":
        return {
            "error_category": "DUPLICATE_IDEMPOTENCY_KEY",
            "error_summary": "An identical semantic claim already exists; no second target operation was attempted.",
        }
    if error_code == "CLAIM_ALREADY_HELD":
        return {
            "error_category": "DUPLICATE_REQUEST_ID",
            "error_summary": "This Gateway request identity is already claimed; no target operation was attempted.",
        }
    return {
        "error_category": "CLAIM_ADMISSION_FAILURE",
        "error_summary": "Atomic claim admission failed; no target operation was attempted. Inspect the claim controller diagnostics before retrying.",
    }


def write_outputs(result: dict) -> None:
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as output:
            output.write("claim_status=acquired\n")
            output.write(f"request_claim_ref={result['request_claim']['ref']}\n")
            output.write(f"idempotency_claim_ref={result.get('idempotency_claim', {}).get('ref', '')}\n")
            output.write(f"idempotency_claim_reused={str(bool(result.get('idempotency_claim', {}).get('reused_existing_tombstone'))).lower()}\n")
            output.write(f"retry_predecessor_verified={str(bool(result.get('retry_predecessor_verified'))).lower()}\n")
            output.write(f"retry_predecessor_issue_number={result.get('retry_predecessor_issue_number', '')}\n")
            output.write(f"retry_failed_run_id={result.get('retry_failed_run_id', '')}\n")
            summary = mutation_evidence_summary(MUTATION_EVIDENCE)
            output.write(f"mutation_count={summary['mutation_count']}\n")
            output.write(f"mutation_evidence_sha256={summary['mutation_evidence_sha256']}\n")
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        lines = [
            "### Atomic Gateway claims",
            "",
            f"- Request claim: acquired ({result['request_claim']['ref']})",
        ]
        if result.get("idempotency_claim"):
            claim_state = "reused existing tombstone" if result["idempotency_claim"].get("reused_existing_tombstone") else "acquired"
            lines.append(f"- Idempotency claim: {claim_state} ({result['idempotency_claim']['ref']})")
        else:
            lines.append("- Idempotency claim: not applicable")
        lines.append("- Claims are durable tombstones; an authorized predecessor-bound release or Bootstrap retry reuses the predecessor tombstone without replacing or releasing it.")
        with open(summary_path, "a", encoding="utf-8") as summary:
            summary.write("\n".join(lines) + "\n")


def main() -> int:
    MUTATION_EVIDENCE.clear()
    parser = argparse.ArgumentParser()
    parser.add_argument("--body-file", required=True)
    args = parser.parse_args()

    try:
        request = parse_request_body(Path(args.body_file).read_text(encoding="utf-8"))
        request_id = request.get("request_id")
        operation = request.get("operation")
        target_repository = (request.get("target") or {}).get("repository")
        params = request.get("params") or {}
        idempotency_key = params.get("idempotency_key") or ""
        if operation == "rest.releases.publish_from_workflow" and not idempotency_key:
            idempotency_key = release_workflow_idempotency_key(target_repository, params)

        expected = {
            "request_id": os.environ["REQUEST_ID"],
            "operation": os.environ["OPERATION"],
            "target_repository": os.environ["TARGET_REPOSITORY"],
            "idempotency_key": os.environ.get("IDEMPOTENCY_KEY", ""),
        }
        if (
            request_id != expected["request_id"]
            or operation != expected["operation"]
            or target_repository != expected["target_repository"]
            or idempotency_key != expected["idempotency_key"]
        ):
            raise ClaimError("CLAIM_REQUEST_IDENTITY_MISMATCH")
        if not isinstance(request_id, str) or not request_id:
            raise ClaimError("CLAIM_REQUEST_ID_INVALID")

        token = os.environ["GATEWAY_APP_TOKEN"]
        gateway_repository = os.environ["GITHUB_REPOSITORY"]
        issue_number = str(int(os.environ["ISSUE_NUMBER"]))
        run_id = str(int(os.environ["GITHUB_RUN_ID"]))
        run_attempt = str(int(os.environ.get("GITHUB_RUN_ATTEMPT", "1")))
        request_digest = os.environ.get("REQUEST_DIGEST", "")
        gateway_sha = os.environ.get("GATEWAY_SHA", "")
        if not re.fullmatch(r"[0-9a-f]{64}", request_digest) or not re.fullmatch(r"[0-9a-f]{40}", gateway_sha):
            raise ClaimError("CLAIM_LIFECYCLE_BINDING_INVALID")
        metadata = {
            "issue_number": issue_number,
            "run_id": run_id,
            "run_attempt": run_attempt,
            "request_id_sha256": sha256_text(request_id),
            "target_repository": target_repository,
            "operation": operation,
            "request_digest": request_digest,
            "gateway_sha": gateway_sha,
            "lifecycle_state": "prepared",
        }
        api = lambda method, path, payload=None: api_request(token, gateway_repository, method, path, payload)

        retry_predecessor = None
        retry_kind = None
        retry_issue_number = params.get("retry_of_issue_number")
        if retry_issue_number is not None:
            if type(retry_issue_number) is not int or retry_issue_number == int(issue_number):
                raise ClaimError("BOOTSTRAP_RETRY_PREDECESSOR_NOT_AUTHORIZED" if operation == "bootstrap.adoption" else "RELEASE_RETRY_PREDECESSOR_NOT_AUTHORIZED")
            if operation == "rest.releases.publish_from_workflow":
                retry_predecessor = load_release_retry_predecessor(
                    api, retry_issue_number, target_repository, idempotency_key
                )
                retry_kind = "release"
            elif operation == "bootstrap.adoption" and params.get("operation") == "template_update_apply":
                retry_predecessor = load_bootstrap_apply_retry_predecessor(
                    api, retry_issue_number, target_repository, request
                )
                retry_kind = "bootstrap"
            else:
                raise ClaimError("BOOTSTRAP_RETRY_PREDECESSOR_NOT_AUTHORIZED")

        _, repository_data = api("GET", "")
        default_branch = repository_data.get("default_branch")
        if not isinstance(default_branch, str) or not default_branch:
            raise ClaimError("CLAIM_DEFAULT_BRANCH_UNAVAILABLE")
        encoded_branch = urllib.parse.quote(default_branch, safe="")
        _, ref_data = api("GET", f"/git/ref/heads/{encoded_branch}")
        main_sha = (ref_data.get("object") or {}).get("sha")
        if not isinstance(main_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", main_sha):
            raise ClaimError("CLAIM_DEFAULT_BRANCH_SHA_INVALID")
        _, commit_data = api("GET", f"/git/commits/{main_sha}")
        tree_sha = (commit_data.get("tree") or {}).get("sha")
        if not isinstance(tree_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", tree_sha):
            raise ClaimError("CLAIM_DEFAULT_BRANCH_TREE_INVALID")

        result = {
            "request_claim": acquire_claim(
                api, kind="request", key=request_id, metadata=metadata, main_sha=main_sha, tree_sha=tree_sha
            )
        }
        if should_claim_idempotency(request):
            claim_key = idempotency_key
            if operation == "workflow.dispatch":
                claim_key = workflow_dispatch_idempotency_key(request)
            try:
                if retry_predecessor is not None and retry_kind == "bootstrap":
                    try:
                        result["bootstrap_retry_claim"] = acquire_claim(
                            api,
                            kind="bootstrap-retry",
                            key="bootstrap-template-update-retry-v1:" + str(retry_predecessor["issue_number"]),
                            metadata=metadata,
                            main_sha=main_sha,
                            tree_sha=tree_sha,
                        )
                    except ClaimError as error:
                        if str(error) == "CLAIM_ALREADY_HELD":
                            raise ClaimError("BOOTSTRAP_RETRY_ALREADY_USED") from error
                        raise
                    result["idempotency_claim"] = reuse_idempotency_claim(
                        api, key=claim_key, target_repository=target_repository,
                        operation=operation, predecessor=retry_predecessor,
                    )
                elif retry_predecessor is not None:
                    result["idempotency_claim"] = reuse_idempotency_claim(
                        api, key=claim_key, target_repository=target_repository,
                        operation=operation, predecessor=retry_predecessor,
                    )
                else:
                    result["idempotency_claim"] = acquire_claim(
                        api, kind="idempotency", key=claim_key, metadata=metadata, main_sha=main_sha, tree_sha=tree_sha
                    )
            except ClaimError as error:
                if operation in {"workflow.dispatch", "rest.releases.publish_bundle", "rest.releases.publish_from_workflow"} and str(error) == "CLAIM_ALREADY_HELD":
                    raise ClaimError("DUPLICATE_IDEMPOTENCY_KEY") from error
                raise
        result.update({
            "status": "acquired",
            "request_id_sha256": metadata["request_id_sha256"],
            "target_repository": target_repository,
            "operation": operation,
            "issue_number": issue_number,
            "run_id": run_id,
            "run_attempt": run_attempt,
            "retry_predecessor_verified": retry_predecessor is not None,
            "retry_predecessor_issue_number": retry_predecessor.get("issue_number", "") if retry_predecessor else "",
            "retry_failed_run_id": retry_predecessor.get("failed_run_id", "") if retry_predecessor else "",
            **mutation_evidence_summary(MUTATION_EVIDENCE),
        })
        write_outputs(result)
        print(json.dumps(result, sort_keys=True))
        return 0
    except (ClaimError, GitHubAPIError, KeyError, ValueError):
        code = sys.exc_info()[1]
        error_code = str(code) if isinstance(code, ClaimError) else "CLAIM_API_OR_ENVIRONMENT_FAILURE"
        details = claim_failure_outputs(error_code)
        error_category = details["error_category"]
        error_summary = details["error_summary"]
        output_path = os.environ.get("GITHUB_OUTPUT")
        if output_path:
            with open(output_path, "a", encoding="utf-8") as output:
                output.write(f"error_code={error_code}\n")
                output.write(f"error_category={error_category}\n")
                output.write("error_stage=atomic_claim\n")
                output.write("error_retryable=false\n")
                output.write(f"error_summary={error_summary}\n")
                summary = mutation_evidence_summary(MUTATION_EVIDENCE)
                output.write(f"mutation_count={summary['mutation_count']}\n")
                output.write(f"mutation_evidence_sha256={summary['mutation_evidence_sha256']}\n")
                output.write("error_mutation_evidence=" + json.dumps(MUTATION_EVIDENCE, separators=(",", ":"), sort_keys=True) + "\n")
        print(json.dumps({"error_code": error_code, **mutation_evidence_summary(MUTATION_EVIDENCE)}, sort_keys=True), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
