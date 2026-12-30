#!/usr/bin/env python3
"""Run the exact Gateway-owned Preview/Apply protocol for enrolled Bootstrap consumers.

Never log repository names or private/internal consumer identities.
"""
from __future__ import annotations

import base64
# Preview diagnostics explain readiness; they never authorize apply or widen scope.

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import bootstrap_consumer_rollout_report as rollout_report
from discover_bootstrap_consumers import DEFAULT_UPDATE_POLICY, LEGACY_DEFAULT_UPDATE_POLICY, GitHub as InventoryGitHub, discover
from classify_bootstrap_release_impact import classify_latest
from reconcile_bootstrap_compatibility import GitHub as ReleaseGitHub, ReconcileError
from gateway.api_contract import (
    BOOTSTRAP_SOURCE_COMMIT,
    BOOTSTRAP_SOURCE_REPOSITORY,
    BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS,
    BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
    BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS,
    parse_request,
    required_permissions_for_request,
)
from gateway import bootstrap_adoption, bootstrap_template_update

API = "https://api.github.com"
CHILD_READ_PERMISSIONS = {"metadata": "read", "contents": "read"}
READ_PERMISSIONS = CHILD_READ_PERMISSIONS
WRITE_PERMISSIONS = {
    "metadata": "read", "contents": "write", "workflows": "write",
    "issues": "write", "pull_requests": "write",
}


class RolloutError(RuntimeError):
    """Fail-closed error without repository identifiers."""


def _rollout_execution_mode(environment: dict[str, str]) -> str:
    """Scheduled runs are read-only; Apply requires a Gateway-authenticated request."""
    event = environment.get("GITHUB_EVENT_NAME", "")
    if event == "schedule":
        return "preview"
    if event != "workflow_dispatch":
        raise RolloutError("CONSUMER_ROLLOUT_EVENT_NOT_ALLOWED")
    if environment.get("BOOTSTRAP_ROLLOUT_SCOPE_EXPANDED", "false").strip().lower() != "true":
        raise RolloutError("CONSUMER_ROLLOUT_SCOPE_NOT_EXPANDED")
    mode = environment.get("BOOTSTRAP_ROLLOUT_MODE", "preview").strip().lower()
    if mode not in {"preview", "apply"}:
        raise RolloutError("CONSUMER_ROLLOUT_MODE_INVALID")
    if (mode == "apply"
            and environment.get("BOOTSTRAP_ROLLOUT_APPLY_SCOPE_CONFIRMED", "false").strip().lower() != "true"):
        raise RolloutError("CONSUMER_APPLY_SCOPE_NOT_CONFIRMED")
    return mode


def _is_self_adoption_target(repository: str) -> bool:
    return isinstance(repository, str) and repository.casefold() == BOOTSTRAP_SOURCE_REPOSITORY.casefold()


def _self_adoption_provenance_is_current(
    repository: str, token: str, source_commit: str, version: str
) -> bool:
    """Read-only proof that GH-021 self-adoption is already merged on the default branch."""
    try:
        if repository.casefold() != BOOTSTRAP_SOURCE_REPOSITORY.casefold():
            return False
        release_tag = version if version.startswith("v") else f"v{version}"
        if (
            not re.fullmatch(r"[0-9a-f]{40}", source_commit)
            or not re.fullmatch(r"v[0-9]+\\.[0-9]+\\.[0-9]+", release_tag)
        ):
            return False
        metadata = _api_request(token, "GET", f"/repos/{repository}")
        default_branch = metadata.get("default_branch")
        if not isinstance(default_branch, str) or not default_branch:
            return False
        manifest_response = _api_request(
            token,
            "GET",
            f"/repos/{repository}/contents/bootstrap-manifest.json?ref={urllib.parse.quote(default_branch, safe='')}",
        )
        encoded = manifest_response.get("content")
        if manifest_response.get("encoding") != "base64" or not isinstance(encoded, str):
            return False
        manifest_bytes = base64.b64decode(re.sub(r"\s+", "", encoded), validate=True)
        manifest = json.loads(manifest_bytes.decode("utf-8"))
        if not isinstance(manifest, dict) or manifest.get("default_branch") != default_branch:
            return False
        provenance = manifest.get("template_provenance")
        if not isinstance(provenance, dict):
            return False
        if (
            provenance.get("used") is not True
            or provenance.get("status") != "SELF_ADOPTED"
            or provenance.get("source_repository") != BOOTSTRAP_SOURCE_REPOSITORY
            or provenance.get("source_commit") != source_commit
            or provenance.get("source_release_tag") != release_tag
        ):
            return False
        candidate = provenance.get("candidate_commit")
        destination_base = provenance.get("destination_base_sha")
        if (
            not isinstance(candidate, str)
            or not re.fullmatch(r"[0-9a-f]{40}", candidate)
            or candidate != destination_base
            or candidate == source_commit
        ):
            return False
        source_comparison = _api_request(
            token, "GET", f"/repos/{repository}/compare/{source_commit}...{candidate}"
        )
        if (
            source_comparison.get("status") != "ahead"
            or source_comparison.get("behind_by") != 0
            or not isinstance(source_comparison.get("ahead_by"), int)
            or source_comparison.get("ahead_by", 0) < 1
        ):
            return False
        destination_comparison = _api_request(
            token, "GET", f"/repos/{repository}/compare/{candidate}...{default_branch}"
        )
        return (
            destination_comparison.get("status") in {"ahead", "identical"}
            and destination_comparison.get("behind_by") == 0
        )
    except Exception:
        # Verification failure is a defer, never permission to apply the generic updater.
        return False


def _rollout_exception_diagnostic(error: Exception, repository: str, stage: str) -> str:
    """Return bounded aggregate diagnostics without consumer identities or credentials."""
    detail = " ".join(str(error).split())
    if repository:
        detail = re.sub(re.escape(repository), "[consumer]", detail, flags=re.IGNORECASE)
    detail = re.sub(r"https?://[^\s)\]}]+", "[url]", detail)
    detail = re.sub(
        r"(?<![A-Za-z0-9])(?:\.\.?/)?[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+",
        "[path]",
        detail,
    )
    detail = re.sub(r"(?i)\bbearer\s+\S+", "Bearer [redacted]", detail)
    detail = re.sub(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b", "[redacted]", detail)
    detail = re.sub(r"(?i)\b(?:token|private[_ -]?key)\s*[=:]\s*\S+", "[redacted]", detail)
    detail = " ".join(detail.split())[:220] or "UNSPECIFIED"
    return f"{stage}:{type(error).__name__}:{detail}"


def _rollout_result_diagnostic(result: dict[str, Any], repository: str, stage: str) -> str:
    data = result.get("data") if isinstance(result, dict) else None
    data = data if isinstance(data, dict) else {}
    plan = data.get("plan") if isinstance(data.get("plan"), dict) else {}

    reason_codes: dict[str, int] = {}
    for container in (data, plan):
        codes = container.get("error_codes")
        if isinstance(codes, list):
            for code in codes[:50]:
                if isinstance(code, str) and re.fullmatch(r"[A-Z0-9_]{2,80}", code):
                    reason_codes[code] = reason_codes.get(code, 0) + 1
        conflicts = container.get("conflicts")
        if isinstance(conflicts, list):
            for conflict in conflicts[:200]:
                code = conflict.get("reason") if isinstance(conflict, dict) else None
                if isinstance(code, str) and re.fullmatch(r"[A-Z0-9_]{2,80}", code):
                    reason_codes[code] = reason_codes.get(code, 0) + 1

    for nested_key in ("gateway_child_validation", "gateway_compatibility"):
        nested = plan.get(nested_key)
        if isinstance(nested, dict):
            for collection_key in ("errors", "error_codes", "conflicts"):
                collection = nested.get(collection_key)
                if isinstance(collection, list):
                    for item in collection[:100]:
                        code = item if isinstance(item, str) else (
                            item.get("error_code") or item.get("reason") or item.get("code")
                            if isinstance(item, dict) else None
                        )
                        if isinstance(code, str) and re.fullmatch(r"[A-Z0-9_]{2,80}", code):
                            reason_codes[code] = reason_codes.get(code, 0) + 1

    top_reason = data.get("error_code") or data.get("reason") or data.get("adoption_status")
    if isinstance(top_reason, str) and re.fullmatch(r"[A-Z0-9_]{2,80}", top_reason):
        reason = top_reason
    elif reason_codes:
        reason = next(iter(reason_codes)) if len(reason_codes) == 1 else "BLOCKED_PLAN_CONFLICTS"
    else:
        reason = "BLOCKED_UNCLASSIFIED_PLAN" if top_reason == "BLOCKED" else (
            top_reason if isinstance(top_reason, str) else
            result.get("status") if isinstance(result, dict) else "UNCLASSIFIED_RESULT"
        )
    if reason_codes:
        code_summary = ", ".join(
            f"{code}={count}" for code, count in sorted(reason_codes.items())
        )[:100]
        detail = f"{reason}: {code_summary}"
    else:
        detail = str(reason)

    # Preserve the useful preview context from the older diagnostic path, but
    # pass it through the same redaction and length bound as every other detail.
    category = data.get("error_category")
    if isinstance(category, str) and re.fullmatch(r"[A-Z0-9_]{2,80}", category):
        detail += f" | category={category}"
    reported_stage = data.get("stage")
    if isinstance(reported_stage, str) and re.fullmatch(r"[a-z0-9_]{2,80}", reported_stage):
        detail += f" | reported_stage={reported_stage}"
    summary_text = data.get("summary")
    exception_class = None
    if isinstance(summary_text, str) and summary_text.strip():
        exception_match = re.search(r"\b([A-Za-z][A-Za-z0-9_]{0,63}(?:Error|Exception))\s*:", summary_text)
        if exception_match:
            exception_class = exception_match.group(1)
        sanitized_summary = _rollout_exception_diagnostic(
            RuntimeError(summary_text), repository, stage
        ).split(":", 2)[-1]
        if sanitized_summary and sanitized_summary != "UNSPECIFIED":
            detail += f" | summary={sanitized_summary[:120]}"
    diagnostic = _rollout_exception_diagnostic(RuntimeError(detail), repository, stage)
    if exception_class:
        diagnostic = diagnostic.replace(
            f"{stage}:RuntimeError:", f"{stage}:{exception_class}:", 1
        )
    return diagnostic


def _record_rollout_diagnostic(
    diagnostics: dict[str, int],
    result: dict[str, Any],
    repository: str,
    stage: str,
) -> str:
    """Record a bounded, privacy-safe diagnostic including nested plan reason codes."""
    diagnostic = _rollout_result_diagnostic(result, repository, stage)
    diagnostics[diagnostic] = diagnostics.get(diagnostic, 0) + 1
    return diagnostic


def _template_source_pin_status(
    source_commit: str,
    *,
    mode: str = "preview",
    preview_source_commit: str = "",
) -> dict[str, Any]:
    normalized = source_commit.strip() if isinstance(source_commit, str) else ""
    preview_normalized = preview_source_commit.strip() if isinstance(preview_source_commit, str) else ""
    primary_match = normalized == BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT
    template_update_allowlist_match = normalized in BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS
    preview_only_allowlist_match = normalized in BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS
    allowlist_match = template_update_allowlist_match or preview_only_allowlist_match
    preview_override = bool(
        mode == "preview"
        and normalized
        and normalized == preview_normalized
        and preview_only_allowlist_match
    )
    return {
        "ready": bool(normalized and allowlist_match and (primary_match or preview_override)),
        "source_sha_present": bool(normalized),
        "primary_match": primary_match,
        "allowlist_match": allowlist_match,
        "preview_override": preview_override,
    }


def _template_source_candidate_allowed(
    candidate_source: str,
    *,
    mode: str,
    preview_source_commit: str = "",
) -> bool:
    """Keep preview-only source pins out of Apply while allowing exact Preview planning."""
    candidate = candidate_source.strip() if isinstance(candidate_source, str) else ""
    preview = preview_source_commit.strip() if isinstance(preview_source_commit, str) else ""
    if mode == "preview" and preview:
        return bool(
            candidate
            and candidate == preview
            and candidate in BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS
        )
    return bool(candidate and candidate in BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS)


def _app_jwt(app_id: int, private_key: str) -> str:
    try:
        import jwt
        now = int(time.time())
        token = jwt.encode(
            {"iat": now - 60, "exp": now + 540, "iss": app_id},
            private_key,
            algorithm="RS256",
        )
        return token.decode("utf-8") if isinstance(token, bytes) else token
    except Exception as error:
        raise RolloutError("APP_JWT_CREATION_FAILED") from error


def _api_request(token: str, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    if not path.startswith("/") or path.startswith("//"):
        raise RolloutError("GITHUB_API_PATH_INVALID")
    data = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        API + path,
        data=data,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "gateway-bootstrap-consumer-rollout",
            **({"Content-Type": "application/json"} if data is not None else {}),
        },
        method=method,
    )
    # Retry only idempotent reads. Apply/GraphQL mutations are reconciled by
    # their deterministic request identity and are never blindly replayed here.
    attempts = 3 if method == "GET" else 1
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=25) as response:
                raw = response.read(1_000_001)
                if len(raw) > 1_000_000:
                    raise RolloutError("GITHUB_API_RESPONSE_TOO_LARGE")
                value = json.loads(raw.decode("utf-8"))
                if not isinstance(value, dict):
                    raise RolloutError("GITHUB_API_RESPONSE_INVALID")
                return value
        except urllib.error.HTTPError as error:
            if method == "GET" and error.code in {429, 500, 502, 503, 504} and attempt + 1 < attempts:
                retry_after = error.headers.get("Retry-After", "")
                try:
                    delay = min(5, max(1, int(retry_after)))
                except (TypeError, ValueError):
                    delay = attempt + 1
                time.sleep(delay)
                continue
            raise RolloutError(f"GITHUB_API_HTTP_{error.code}") from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            if method == "GET" and attempt + 1 < attempts:
                time.sleep(attempt + 1)
                continue
            raise RolloutError("GITHUB_API_REQUEST_FAILED") from error
        except (UnicodeError, json.JSONDecodeError) as error:
            raise RolloutError("GITHUB_API_RESPONSE_INVALID") from error
    raise RolloutError("GITHUB_API_RETRY_EXHAUSTED")


def mint_target_token(app_id: int, private_key: str, installation_id: int,
                      repository_id: int, permissions: dict[str, str]) -> str:
    if type(repository_id) is not int or repository_id <= 0:
        raise RolloutError("TARGET_REPOSITORY_ID_INVALID")
    result = _api_request(
        _app_jwt(app_id, private_key),
        "POST",
        f"/app/installations/{installation_id}/access_tokens",
        {"repository_ids": [repository_id], "permissions": permissions},
    )
    token, repositories, granted = result.get("token"), result.get("repositories"), result.get("permissions")
    if not isinstance(token, str) or not token or not isinstance(repositories, list) or len(repositories) != 1:
        raise RolloutError("TARGET_TOKEN_SCOPE_UNVERIFIABLE")
    if not isinstance(repositories[0], dict) or repositories[0].get("id") != repository_id:
        raise RolloutError("TARGET_TOKEN_REPOSITORY_MISMATCH")
    if not isinstance(granted, dict) or any(granted.get(key) != value for key, value in permissions.items()):
        raise RolloutError("TARGET_TOKEN_PERMISSION_MISMATCH")
    return token


def _request(repository: str, request_id: str, source_commit: str, mode: str,
             binding: dict[str, Any] | None = None):
    params: dict[str, Any] = {
        "contract_version": 1,
        "operation": mode,
        "source_commit": source_commit,
    }
    if binding:
        params.update(binding)
    body = "gateway-request:v1\n" + json.dumps({
        "schema_version": 1,
        "request_id": request_id,
        "operation": "bootstrap.adoption",
        "target": {"repository": repository},
        "params": params,
    }, sort_keys=True, separators=(",", ":"))
    try:
        return parse_request(body)
    except Exception as error:
        raise RolloutError("SYNTHETIC_GATEWAY_REQUEST_REJECTED") from error


def _legacy_request(repository: str, request_id: str, mode: str,
                    binding: dict[str, Any] | None = None):
    params: dict[str, Any] = {
        "contract_version": 1,
        "operation": mode,
        "source_commit": BOOTSTRAP_SOURCE_COMMIT,
        "profile": "standard-agent",
    }
    if binding:
        params.update(binding)
    body = "gateway-request:v1\n" + json.dumps({
        "schema_version": 1,
        "request_id": request_id,
        "operation": "bootstrap.adoption",
        "target": {"repository": repository},
        "params": params,
    }, sort_keys=True, separators=(",", ":"))
    try:
        return parse_request(body)
    except Exception as error:
        raise RolloutError("SYNTHETIC_LEGACY_ADOPTION_REQUEST_REJECTED") from error


def _legacy_idempotency_key(repository: str, base_sha: str, plan_digest: str) -> str:
    import hashlib
    payload = "\n".join((repository.casefold(), BOOTSTRAP_SOURCE_COMMIT, base_sha, plan_digest))
    return "bootstrap-adoption-v1:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _target_permissions(request: Any) -> dict[str, str]:
    return {"metadata": "read", **required_permissions_for_request(request)}


def _legacy_apply_result_disposition(applied: dict[str, Any]) -> str:
    data = applied.get("data")
    if applied.get("status") != "ok" or not isinstance(data, dict):
        return "failed"
    result = data.get("apply_result")
    status = data.get("adoption_status")
    pull_number = result.get("pull_request_number") if isinstance(result, dict) else None
    if data.get("read_back_verified") is not True or type(pull_number) is not int or pull_number <= 0:
        return "failed"
    if status == "PULL_REQUEST_CREATED":
        return "updated"
    if status == "EXISTING_PR":
        return "no_change"
    return "failed"


def _execute(request: Any, *, target_token: str, child_token: str, gateway_token: str,
             app_id: int, installation_id: int, repository_id: int,
             source_root: str, actor_id: str, actor_login: str,
             adapter: Any = bootstrap_template_update.execute) -> dict[str, Any]:
    os.environ["GH_APP_TOKEN"] = target_token
    os.environ["GH_TOKEN"] = target_token
    os.environ["GATEWAY_CHILD_APP_TOKEN"] = child_token
    os.environ["GATEWAY_ACTOR_ID"] = actor_id
    os.environ["GATEWAY_ACTOR_LOGIN"] = actor_login
    os.environ["BOOTSTRAP_SOURCE_ROOT"] = source_root
    result = adapter(
        request,
        target_app_token=target_token,
        child_app_token=child_token,
        gateway_token=gateway_token,
        target_app_id=app_id,
        target_installation_id=installation_id,
        target_repository_id=repository_id,
    )
    if not isinstance(result, dict) or not isinstance(result.get("data"), dict):
        raise RolloutError("GATEWAY_TEMPLATE_UPDATE_RESULT_INVALID")
    return result


def _apply_result_disposition(applied: dict[str, Any]) -> str:
    data = applied.get("data")
    if applied.get("status") != "ok" or not isinstance(data, dict):
        return "failed"
    status = data.get("adoption_status")
    pull_number = data.get("pull_request_number")
    if (type(pull_number) is int and pull_number > 0
            and status in {"PULL_REQUEST_CREATED", "EXISTING_PR_UPDATED"}
            and data.get("writes_performed") is True):
        return "updated"
    if (type(pull_number) is int and pull_number > 0
            and status in {"EXISTING_PR", "EXISTING_PR_ALREADY_UPDATED"}
            and data.get("no_writes") is True):
        return "no_change"
    if (status == "NOOP" and data.get("no_writes") is True
            and data.get("writes_performed") is False):
        return "no_change"
    return "failed"



def _tracking_issue_number(applied: dict[str, Any]) -> int | None:
    result = applied.get("apply_result")
    if not isinstance(result, dict):
        return None
    number = result.get("issue_number") or result.get("tracking_issue_number")
    return number if type(number) is int and number > 0 else None


def _reconcile_applied_pull_request(
    repository: str,
    applied: dict[str, Any],
    *,
    target_token: str,
    source_commit: str,
    update_policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read back the exact Apply PR and reconcile native auto-merge and tracking Issue."""
    data = applied.get("data")
    if applied.get("status") != "ok" or not isinstance(data, dict):
        return {"outcome": "deferred", "reason": "APPLY_RESULT_NOT_VERIFIED"}
    number = data.get("pull_request_number")
    head_sha = data.get("head_sha")
    issue_number = _tracking_issue_number(data)
    if type(number) is not int or number <= 0 or not isinstance(head_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", head_sha):
        return {"outcome": "deferred", "reason": "PR_BINDING_UNAVAILABLE"}
    owner, name = repository.split("/", 1)
    encoded = urllib.parse.quote
    pull = _api_request(target_token, "GET", f"/repos/{encoded(owner)}/{encoded(name)}/pulls/{number}")
    head, base = pull.get("head") or {}, pull.get("base") or {}
    head_repo, base_repo = head.get("repo") or {}, base.get("repo") or {}
    if (
        pull.get("number") != number
        or (head_repo.get("full_name") or "").casefold() != repository.casefold()
        or (base_repo.get("full_name") or "").casefold() != repository.casefold()
        or head.get("sha") != head_sha
        or not isinstance(head.get("ref"), str)
        or not isinstance(base.get("ref"), str)
    ):
        return {"outcome": "deferred", "reason": "PR_IDENTITY_OR_HEAD_MISMATCH"}
    body = pull.get("body") or ""
    if issue_number is None:
        match = re.search(r"(?i)\bcloses\s+#([1-9][0-9]*)\b", body)
        issue_number = int(match.group(1)) if match else None
    if issue_number is None or not re.search(rf"(?i)\bcloses\s+#{issue_number}\b", body):
        return {"outcome": "deferred", "reason": "TRACKING_ISSUE_BINDING_MISSING"}
    issue = _api_request(target_token, "GET", f"/repos/{encoded(owner)}/{encoded(name)}/issues/{issue_number}")
    issue_body = issue.get("body") or ""
    if (
        issue.get("number") != issue_number
        or "Machine correlation marker:" not in issue_body
        or not (
            f"template-update-source:{source_commit}" in issue_body
            or f"bootstrap-adoption-source:{source_commit}:" in issue_body
        )
    ):
        return {"outcome": "deferred", "reason": "TRACKING_ISSUE_IDENTITY_MISMATCH"}
    if pull.get("merged") is True or pull.get("merged_at"):
        if issue.get("state") == "open":
            _api_request(target_token, "PATCH", f"/repos/{encoded(owner)}/{encoded(name)}/issues/{issue_number}", {
                "state": "closed", "state_reason": "completed",
            })
            issue = _api_request(target_token, "GET", f"/repos/{encoded(owner)}/{encoded(name)}/issues/{issue_number}")
        if issue.get("state") != "closed":
            return {"outcome": "deferred", "reason": "MERGED_PR_TRACKING_ISSUE_CLOSE_UNVERIFIED"}
        return {"outcome": "merged", "tracking_issue_closed": True, "pull_request_number": number, "head_branch": head["ref"], "head_sha": head["sha"], "base_branch": base["ref"], "merge_commit_sha": pull.get("merge_commit_sha")}
    if pull.get("state") != "open":
        return {"outcome": "closed_unmerged", "tracking_issue_closed": False, "pull_request_number": number}
    if pull.get("draft") is True:
        return {"outcome": "deferred", "reason": "DRAFT_PR"}
    policy = update_policy or DEFAULT_UPDATE_POLICY
    if policy.get("enabled") is not True:
        return {"outcome": "deferred", "reason": "DESTINATION_UPDATE_POLICY_DISABLED"}
    if policy.get("auto_merge") == "never":
        return {"outcome": "pull_request_ready", "pull_request_number": number, "reason": "DESTINATION_AUTO_MERGE_RESTRICTED"}
    labels = {
        str(item.get("name", "")).casefold()
        for item in (pull.get("labels") or []) if isinstance(item, dict)
    }
    opt_out = {"no-auto-merge", "bootstrap:no-auto-merge", "automerge-disabled", "do-not-automerge"}
    if labels & opt_out or re.search(r"(?im)^\s*Bootstrap-Auto-Merge:\s*(?:disabled|off|false|no)\s*$", body):
        return {"outcome": "deferred", "reason": "AUTO_MERGE_EXPLICITLY_DISABLED"}
    repo_info = _api_request(target_token, "GET", f"/repos/{encoded(owner)}/{encoded(name)}")
    if repo_info.get("allow_auto_merge") is not True:
        return {"outcome": "deferred", "reason": "REPOSITORY_AUTO_MERGE_POLICY_DISABLED"}
    if pull.get("mergeable") is not True or pull.get("mergeable_state") == "dirty":
        return {"outcome": "deferred", "reason": "PR_MERGEABILITY_UNVERIFIED_OR_CONFLICTED"}
    node_id = pull.get("node_id")
    if not isinstance(node_id, str) or not node_id:
        return {"outcome": "deferred", "reason": "PR_NODE_ID_UNAVAILABLE"}
    query = "query($id:ID!){node(id:$id){... on PullRequest{autoMergeRequest{enabledAt mergeMethod}}}}"
    current = _api_request(target_token, "POST", "/graphql", {"query": query, "variables": {"id": node_id}})
    node = ((current.get("data") or {}).get("node") or {})
    auto_request = node.get("autoMergeRequest")
    if not auto_request:
        if repo_info.get("allow_squash_merge") is True:
            method = "SQUASH"
        elif repo_info.get("allow_merge_commit") is True:
            method = "MERGE"
        elif repo_info.get("allow_rebase_merge") is True:
            method = "REBASE"
        else:
            return {"outcome": "deferred", "reason": "NO_ALLOWED_MERGE_METHOD"}
        mutation = (
            "mutation($id:ID!,$method:PullRequestMergeMethod!){"
            "enablePullRequestAutoMerge(input:{pullRequestId:$id,mergeMethod:$method}){"
            "pullRequest{autoMergeRequest{enabledAt mergeMethod}}}}"
        )
        enabled = _api_request(target_token, "POST", "/graphql", {
            "query": mutation, "variables": {"id": node_id, "method": method},
        })
        if enabled.get("errors"):
            return {"outcome": "deferred", "reason": "AUTO_MERGE_ENABLE_REJECTED"}
        node = (((enabled.get("data") or {}).get("enablePullRequestAutoMerge") or {}).get("pullRequest") or {})
        auto_request = node.get("autoMergeRequest")
    if not isinstance(auto_request, dict) or not auto_request.get("enabledAt"):
        return {"outcome": "deferred", "reason": "AUTO_MERGE_READBACK_UNVERIFIED"}
    return {"outcome": "auto_merge_enabled", "pull_request_number": number}



def _request_gateway_branch_cleanup(
    consumer: dict[str, Any],
    lifecycle: dict[str, Any],
    *,
    target_token: str,
    gateway_token: str,
) -> str:
    """Ask Gateway to retire a merged public consumer branch; never delete it here."""
    if consumer.get("visibility") != "public":
        return "private_target_cleanup_not_disclosed"
    repository = consumer.get("repository")
    repository_id = consumer.get("repository_id")
    pull_number = lifecycle.get("pull_request_number")
    branch = lifecycle.get("head_branch")
    head_sha = lifecycle.get("head_sha")
    base_branch = lifecycle.get("base_branch")
    merge_sha = lifecycle.get("merge_commit_sha")
    if (
        not isinstance(repository, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository)
        or type(repository_id) is not int or type(pull_number) is not int
        or not isinstance(branch, str) or not branch
        or not isinstance(head_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", head_sha)
        or not isinstance(base_branch, str) or not base_branch
        or not isinstance(merge_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", merge_sha)
    ):
        return "cleanup_binding_unavailable"
    owner, name = repository.split("/", 1)
    encoded = urllib.parse.quote
    try:
        branch_ref = _api_request(
            target_token, "GET",
            f"/repos/{encoded(owner)}/{encoded(name)}/git/ref/heads/{encoded(branch, safe='')}",
        )
    except RolloutError as error:
        if "GITHUB_API_HTTP_404" in str(error):
            return "branch_already_absent"
        raise
    actual_head = ((branch_ref.get("object") or {}).get("sha"))
    if actual_head != head_sha:
        return "branch_head_changed"
    base_ref = _api_request(
        target_token, "GET",
        f"/repos/{encoded(owner)}/{encoded(name)}/git/ref/heads/{encoded(base_branch, safe='')}",
    )
    default_sha = ((base_ref.get("object") or {}).get("sha"))
    if not isinstance(default_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", default_sha):
        return "default_branch_readback_unavailable"
    request_id = f"bootstrap-rollout-branch-cleanup-{repository_id}-{pull_number}-{head_sha[:12]}"
    gateway_repo = "mojtaba-arvin/github-agent-gateway"
    query = urllib.parse.urlencode({"q": f"repo:{gateway_repo} in:body {request_id}"})
    found = _api_request(gateway_token, "GET", f"/search/issues?{query}")
    for item in found.get("items") or []:
        if request_id in (item.get("body") or ""):
            return "gateway_request_already_opened"
    request_body = {
        "schema_version": 1,
        "request_id": request_id,
        "operation": "rest.refs.delete",
        "target": {"repository": repository},
        "params": {
            "ref": f"heads/{branch}",
            "expected_sha": head_sha,
            "expected_default_branch_sha": default_sha,
            "lifecycle_disposition": "DISCARD",
            "lifecycle_evidence": (
                f"PR #{pull_number} is merged and read back as merged; merge commit {merge_sha} is recorded. "
                f"The exact tracking Issue is closed and read back. The target branch ref was read back at "
                f"{head_sha}, and the current base branch {base_branch} was read back at {default_sha}. "
                "The branch's work is already integrated by the merged PR; discard only this obsolete ref."
            ),
            "confirm_no_linked_issue_work": True,
            "confirm_unique_content_discard": True,
        },
    }
    body = "gateway-request:v1\n" + json.dumps(request_body, sort_keys=True, separators=(",", ":"))
    _api_request(gateway_token, "POST", f"/repos/{gateway_repo}/issues", {
        "title": f"[Gateway Request] rest.refs.delete — merged Bootstrap consumer branch",
        "body": body,
    })
    return "gateway_request_created"


def _legacy_lifecycle_payload(applied: dict[str, Any]) -> dict[str, Any] | None:
    # Only the adapter's verified read-back may supply lifecycle identifiers.
    data = applied.get("data")
    result = data.get("apply_result") if isinstance(data, dict) else None
    if (applied.get("status") != "ok" or not isinstance(data, dict)
            or data.get("read_back_verified") is not True or not isinstance(result, dict)):
        return None
    number = result.get("pull_request_number")
    head_sha = result.get("head_sha")
    issue_number = result.get("issue_number") or result.get("tracking_issue_number")
    if (type(number) is not int or number <= 0
            or not isinstance(head_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", head_sha)
            or type(issue_number) is not int or issue_number <= 0):
        return None
    return {
        "status": "ok",
        "data": {
            "pull_request_number": number,
            "head_sha": head_sha,
            "apply_result": {"issue_number": issue_number},
        },
    }


def _initial_rollout_counts(enrolled_count: int, legacy_candidate_count: int) -> dict[str, int]:
    """Initialize every outcome bucket before any consumer can take a branch."""
    return {
        "eligible": enrolled_count,
        "policy_opt_out": 0,
        "policy_restricted": 0,
        "preview_ready": 0,
        "updated": 0,
        "no_change": 0,
        "merged": 0,
        "auto_merge_enabled": 0,
        "deferred": 0,
        "failed": 0,
        "self_adoption_deferred": 0,
        "branch_cleanup_requested": 0,
        "legacy": legacy_candidate_count,
        "legacy_updated": 0,
        "legacy_no_change": 0,
        "legacy_deferred": 0,
        "legacy_failed": 0,
        "legacy_preview_ready": 0,
        "legacy_merged": 0,
        "legacy_auto_merge_enabled": 0,
        "legacy_pr_ready": 0,
        "legacy_branch_cleanup_requested": 0,
        "preview_only": 0,
    }


def _write_summary(counts: dict[str, int], classification: str, version: str) -> None:
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary:
        return
    with open(summary, "a", encoding="utf-8") as handle:
        handle.write("## Bootstrap consumer rollout\n\n")
        handle.write(f"- Verified Bootstrap release: {version}\n")
        handle.write(f"- Release impact: {classification}\n")
        for key in (
            "eligible", "preview_ready", "updated", "no_change", "merged",
            "auto_merge_enabled", "branch_cleanup_requested", "deferred", "failed",
            "legacy", "legacy_updated", "legacy_no_change", "legacy_deferred",
            "legacy_failed", "legacy_merged", "legacy_auto_merge_enabled",
            "legacy_pr_ready", "legacy_branch_cleanup_requested", "self_adoption_deferred",
        ):
            handle.write(f"- {key.replace('_', ' ').title()}: {counts.get(key, 0)}\n")


def _verified_gateway_actor_context(
    gateway_token: str,
    source_issue_number: str,
    request_id: str,
    actor_id: str,
    actor_login: str,
) -> tuple[str, str]:
    """Accept commit identity only when GH-001 injected the author of the exact Apply request."""
    if (not gateway_token or not source_issue_number.isdigit()
            or not request_id or not actor_id.isdigit()
            or not re.fullmatch(r"[A-Za-z0-9-]+", actor_login)):
        raise RolloutError("GATEWAY_REQUESTER_CONTEXT_UNAVAILABLE")
    issue_number = int(source_issue_number)
    issue = _api_request(
        gateway_token, "GET",
        f"/repos/mojtaba-arvin/github-agent-gateway/issues/{issue_number}",
    )
    user = issue.get("user") if isinstance(issue, dict) else None
    if (not isinstance(user, dict) or type(user.get("id")) is not int
            or str(user.get("id")) != actor_id or user.get("login") != actor_login
            or issue.get("number") != issue_number):
        raise RolloutError("GATEWAY_REQUESTER_AUTHOR_MISMATCH")
    body = issue.get("body")
    if not isinstance(body, str):
        raise RolloutError("GATEWAY_REQUEST_BODY_UNAVAILABLE")
    marker, separator, raw = body.partition("\n")
    if marker != "gateway-request:v1" or not separator:
        raise RolloutError("GATEWAY_REQUEST_BODY_INVALID")
    try:
        request = json.loads(raw)
    except (TypeError, ValueError):
        raise RolloutError("GATEWAY_REQUEST_BODY_INVALID") from None
    if not isinstance(request, dict):
        raise RolloutError("GATEWAY_REQUEST_BODY_INVALID")
    params = request.get("params")
    inputs = params.get("inputs") if isinstance(params, dict) else None
    target = request.get("target")
    if (
        request.get("request_id") != request_id
        or request.get("operation") != "workflow.dispatch"
        or not isinstance(target, dict)
        or target.get("repository") != "mojtaba-arvin/github-agent-gateway"
        or not isinstance(params, dict)
        or params.get("workflow") not in {
            "bootstrap-consumer-rollout.yml",
            ".github/workflows/bootstrap-consumer-rollout.yml",
        }
        or params.get("ref") != "main"
        or params.get("source_issue_number_input") != "source_issue_number"
        or params.get("actor_id_input") != "actor_id"
        or params.get("actor_login_input") != "actor_login"
        or not isinstance(inputs, dict)
        or inputs.get("scope_expanded") is not True
        or inputs.get("mode") != "apply"
        or inputs.get("apply_scope_confirmed") is not True
    ):
        raise RolloutError("GATEWAY_APPLY_REQUEST_BINDING_MISMATCH")
    os.environ["GATEWAY_ACTOR_ID"] = actor_id
    os.environ["GATEWAY_ACTOR_LOGIN"] = actor_login
    if bootstrap_adoption._actor_commit_identity() is None:
        raise RolloutError("GATEWAY_ACTOR_IDENTITY_NOT_TRUSTED")
    return actor_id, actor_login


def _write_rollout_report(
    *,
    records: list[dict[str, Any]],
    counts: dict[str, int],
    classification: str,
    version: str,
    source_commit: str,
    rollout_mode: str,
    inventory_complete: bool,
    status: str,
) -> str | None:
    report_directory = os.environ.get("BOOTSTRAP_ROLLOUT_REPORT_DIR", "").strip()
    if not report_directory:
        return None
    run_id = os.environ.get("GITHUB_RUN_ID", "1")
    run_attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
    if not re.fullmatch(r"[1-9][0-9]{0,19}", run_id):
        run_id = "1"
    if not re.fullmatch(r"[1-9][0-9]{0,4}", run_attempt):
        run_attempt = "1"
    request_id = (
        os.environ.get("BOOTSTRAP_REPORT_REQUEST_ID", "").strip()
        or os.environ.get("GATEWAY_REQUEST_ID", "").strip()
        or f"scheduled-{run_id}-{run_attempt}"
    )
    scope_expanded = (
        os.environ.get("GITHUB_EVENT_NAME") == "schedule"
        or os.environ.get("BOOTSTRAP_ROLLOUT_SCOPE_EXPANDED", "false").strip().lower() == "true"
    )
    report = rollout_report.build_report(
        request_id=request_id,
        run_id=run_id,
        run_attempt=run_attempt,
        mode=rollout_mode,
        scope_expanded=scope_expanded,
        inventory_complete=inventory_complete,
        classification=classification or "CLASSIFICATION_UNAVAILABLE",
        version=version or "unknown",
        source_commit=source_commit or "",
        counts=counts,
        records=records,
        status=status,
    )
    digest = rollout_report.write_report(
        report, Path(report_directory) / rollout_report.REPORT_FILENAME
    )
    print(json.dumps({
        "rollout_report_written": True,
        "report_sha256": digest,
        "target_count": report["target_count"],
        "writes_performed": report["writes_performed"],
        "status": report["status"],
    }, sort_keys=True))
    return digest


def run() -> int:
    rollout_mode = "preview"
    counts = _initial_rollout_counts(0, 0)
    records: list[dict[str, Any]] = []
    records_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    inventory_complete = False
    classification_name = "CLASSIFICATION_UNAVAILABLE"
    version = "unknown"
    source_commit = ""
    report_written = False
    try:
        rollout_mode = _rollout_execution_mode(os.environ)
        app_id = int(os.environ.get("GATEWAY_APP_ID", ""))
        installation_id = int(os.environ.get("GATEWAY_INSTALLATION_ID", ""))
        actor_id = os.environ.get("GATEWAY_ACTOR_ID", "")
        actor_login = os.environ.get("GATEWAY_ACTOR_LOGIN", "")
        inventory_token = os.environ.get("GATEWAY_INSTALLATION_TOKEN", "")
        gateway_token = os.environ.get("GITHUB_TOKEN", "")
        private_key = os.environ.get("GATEWAY_APP_PRIVATE_KEY", "")
        source_root = os.environ.get("BOOTSTRAP_SOURCE_ROOT", "")
        legacy_source_root = os.environ.get("BOOTSTRAP_LEGACY_SOURCE_ROOT", "")
        expected_source = os.environ.get("BOOTSTRAP_SOURCE_COMMIT", "").strip()
        template_source_ready = os.environ.get("BOOTSTRAP_TEMPLATE_SOURCE_READY", "false").lower() == "true"
        if (app_id <= 0 or installation_id <= 0 or not inventory_token or not gateway_token
                or not private_key or not legacy_source_root):
            raise RolloutError("ROLLOUT_RUNTIME_IDENTITY_UNAVAILABLE")
        if rollout_mode == "apply":
            actor_id, actor_login = _verified_gateway_actor_context(
                gateway_token,
                os.environ.get("GATEWAY_SOURCE_ISSUE_NUMBER", ""),
                os.environ.get("GATEWAY_REQUEST_ID", ""),
                actor_id,
                actor_login,
            )
        else:
            actor_id = ""
            actor_login = ""
            os.environ["GATEWAY_ACTOR_ID"] = ""
            os.environ["GATEWAY_ACTOR_LOGIN"] = ""
        legacy_root = Path(legacy_source_root).resolve()
        if not legacy_root.is_dir():
            raise RolloutError("PINNED_LEGACY_BOOTSTRAP_SOURCE_MISSING")

        release_gh = ReleaseGitHub(
            os.environ.get("BOOTSTRAP_GITHUB_TOKEN", inventory_token),
            os.environ.get("GATEWAY_GITHUB_TOKEN", inventory_token),
        )
        try:
            preview_source_commit = os.environ.get("BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMIT", "").strip()
            classification = classify_latest(
                release_gh,
                preview_source_commit=preview_source_commit,
                mode=rollout_mode,
            )
        except Exception:
            classification = {
                "classification": "CLASSIFICATION_UNAVAILABLE",
                "blocked": True,
                "consumer_update_required": False,
                "target": None,
                "baseline": None,
            }
        classification_name = str(
            classification.get("classification") or "CLASSIFICATION_UNAVAILABLE"
        )
        target = classification.get("target")
        baseline = classification.get("baseline")
        version = target.get("version", "") if isinstance(target, dict) else (
            baseline.get("version", "") if isinstance(baseline, dict) else "unknown"
        )
        template_update_allowed = False
        source_commit = ""
        preview_source_commit = os.environ.get("BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMIT", "").strip()
        pin_status = _template_source_pin_status(
            expected_source,
            mode=rollout_mode,
            preview_source_commit=preview_source_commit,
        )
        if (classification.get("blocked") is not True
                and classification.get("consumer_update_required") is True
                and template_source_ready and pin_status["ready"]):
            if preview_source_commit:
                if (
                    rollout_mode != "preview"
                    or expected_source != preview_source_commit
                    or classification.get("preview_source_commit") != preview_source_commit
                ):
                    raise RolloutError("PREVIEW_SOURCE_OVERRIDE_MISMATCH")
                candidate_source = preview_source_commit
            else:
                if not isinstance(target, dict) or target.get("release_commit") != expected_source:
                    raise RolloutError("CLASSIFIED_RELEASE_SOURCE_CHANGED")
                candidate_source = target.get("release_commit")
            if isinstance(candidate_source, str) and _template_source_candidate_allowed(
                candidate_source, mode=rollout_mode, preview_source_commit=preview_source_commit
            ):
                root = Path(source_root).resolve()
                if not root.is_dir():
                    raise RolloutError("BOOTSTRAP_SOURCE_CHECKOUT_MISSING")
                source_commit = candidate_source
                template_update_allowed = True

        gateway_metadata, _ = InventoryGitHub(inventory_token).get("/repos/mojtaba-arvin/github-agent-gateway")
        gateway_repository_id = gateway_metadata.get("id")
        if type(gateway_repository_id) is not int or gateway_metadata.get("visibility") != "public":
            raise RolloutError("GATEWAY_REPOSITORY_ID_UNVERIFIABLE")
        inventory = discover(
            InventoryGitHub(inventory_token),
            gateway_repository="mojtaba-arvin/github-agent-gateway",
            gateway_repository_id=gateway_repository_id,
            app_id=app_id,
        )
        if inventory.get("inventory_complete") is not True:
            raise RolloutError("INSTALLATION_INVENTORY_INCOMPLETE")

        inventory_complete = True
        consumers = inventory["enrolled"]
        legacy_candidates = inventory["legacy_migration_candidates"]
        counts = _initial_rollout_counts(len(consumers), len(legacy_candidates))
        diagnostics: dict[str, int] = {}
        records = []
        records_by_key = {}
        for consumer in consumers:
            repository = consumer["repository"]
            record = rollout_report.new_target_record(repository, "schema_v2")
            records.append(record)
            records_by_key[("schema_v2", repository)] = record
        for consumer in legacy_candidates:
            repository = consumer["repository"]
            record = rollout_report.new_target_record(repository, "legacy")
            records.append(record)
            records_by_key[("legacy", repository)] = record

        # Legacy migration is independent of release-impact classification.
        # The pinned initial-adoption adapter writes only a reviewed PR.
        for consumer in legacy_candidates:
            repository_id = consumer["repository_id"]
            repository = consumer["repository"]
            record = records_by_key[("legacy", repository)]
            stage = "preview"
            preview_data: dict[str, Any] = {}
            try:
                preview_request = _legacy_request(
                    repository, f"bootstrap-legacy-{repository_id}-preview", "preview"
                )
                preview_token = mint_target_token(
                    app_id, private_key, installation_id, repository_id,
                    _target_permissions(preview_request),
                )
                child_token = mint_target_token(
                    app_id, private_key, installation_id, repository_id,
                    CHILD_READ_PERMISSIONS,
                )
                preview = _execute(
                    preview_request, target_token=preview_token, child_token=child_token,
                    gateway_token=gateway_token, app_id=app_id,
                    installation_id=installation_id, repository_id=repository_id,
                    source_root=str(legacy_root), actor_id=actor_id, actor_login=actor_login,
                    adapter=bootstrap_adoption.execute,
                )
                preview_data = preview["data"]
                preview_status = preview_data.get("adoption_status")
                if preview.get("status") == "ok" and preview_status == "ALREADY_ADOPTED":
                    counts["legacy_no_change"] += 1
                    rollout_report.update_target_record(
                        record, status="no_change", stage="complete", preview_data=preview_data
                    )
                    continue
                if (preview.get("status") != "ok" or preview_status != "READY"
                        or preview_data.get("writes_performed") is not False):
                    counts["legacy_deferred"] += 1
                    diagnostic = _rollout_result_diagnostic(preview, repository, "preview")
                    diagnostics[diagnostic] = diagnostics.get(diagnostic, 0) + 1
                    rollout_report.update_target_record(
                        record, status="deferred", stage="preview",
                        diagnostic=diagnostic, preview_data=preview_data,
                    )
                    continue
                base_sha = preview_data.get("destination_base_sha")
                plan_digest = preview_data.get("plan_digest")
                if not isinstance(base_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", base_sha):
                    raise RolloutError("LEGACY_PREVIEW_BASE_SHA_INVALID")
                if not isinstance(plan_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", plan_digest):
                    raise RolloutError("LEGACY_PREVIEW_PLAN_DIGEST_INVALID")
                if rollout_mode == "preview":
                    counts["legacy_preview_ready"] += 1
                    counts["preview_only"] += 1
                    rollout_report.update_target_record(
                        record, status="preview_ready", stage="preview", preview_data=preview_data
                    )
                    continue
                binding = {
                    "destination_base_sha": base_sha,
                    "plan_digest": plan_digest,
                    "idempotency_key": _legacy_idempotency_key(repository, base_sha, plan_digest),
                }
                stage = "apply_token"
                apply_request = _legacy_request(
                    repository, f"bootstrap-legacy-{repository_id}-apply", "apply", binding
                )
                write_token = mint_target_token(
                    app_id, private_key, installation_id, repository_id,
                    _target_permissions(apply_request),
                )
                stage = "apply"
                applied = _execute(
                    apply_request, target_token=write_token, child_token=child_token,
                    gateway_token=gateway_token, app_id=app_id,
                    installation_id=installation_id, repository_id=repository_id,
                    source_root=str(legacy_root), actor_id=actor_id, actor_login=actor_login,
                    adapter=bootstrap_adoption.execute,
                )
                disposition = _legacy_apply_result_disposition(applied)
                if disposition in {"updated", "no_change"}:
                    rollout_report.update_target_record(
                        record, status=disposition, stage="apply",
                        preview_data=preview_data, applied=applied,
                    )
                    lifecycle_payload = _legacy_lifecycle_payload(applied)
                    if lifecycle_payload is None:
                        counts["legacy_deferred"] += 1
                        rollout_report.update_target_record(
                            record, status="deferred", stage="lifecycle",
                            diagnostic="lifecycle:RuntimeError:LIFECYCLE_PAYLOAD_UNAVAILABLE",
                            preview_data=preview_data, applied=applied,
                        )
                        continue
                    stage = "lifecycle"
                    lifecycle = _reconcile_applied_pull_request(
                        repository,
                        lifecycle_payload,
                        target_token=write_token,
                        source_commit=BOOTSTRAP_SOURCE_COMMIT,
                        update_policy=consumer.get("update_policy") or LEGACY_DEFAULT_UPDATE_POLICY,
                    )
                    if lifecycle["outcome"] == "merged":
                        counts["legacy_merged"] += 1
                        rollout_report.update_target_record(
                            record, status="merged", stage="lifecycle",
                            preview_data=preview_data, applied=applied, lifecycle=lifecycle,
                        )
                        stage = "branch_cleanup"
                        cleanup = _request_gateway_branch_cleanup(
                            consumer, lifecycle, target_token=write_token, gateway_token=gateway_token
                        )
                        if cleanup in {
                            "gateway_request_created", "gateway_request_already_opened", "branch_already_absent"
                        }:
                            counts["legacy_branch_cleanup_requested"] += 1
                            rollout_report.update_target_record(
                                record, status="branch_cleanup_requested", stage="branch_cleanup",
                                preview_data=preview_data, applied=applied, lifecycle=lifecycle,
                            )
                        else:
                            counts["legacy_deferred"] += 1
                            rollout_report.update_target_record(
                                record, status="deferred", stage="branch_cleanup",
                                diagnostic="branch_cleanup:RuntimeError:BRANCH_CLEANUP_REQUEST_FAILED",
                                preview_data=preview_data, applied=applied, lifecycle=lifecycle,
                            )
                    elif lifecycle["outcome"] == "auto_merge_enabled":
                        counts["legacy_auto_merge_enabled"] += 1
                        rollout_report.update_target_record(
                            record, status="auto_merge_enabled", stage="lifecycle",
                            preview_data=preview_data, applied=applied, lifecycle=lifecycle,
                        )
                    elif lifecycle["outcome"] == "pull_request_ready":
                        counts["legacy_pr_ready"] += 1
                        rollout_report.update_target_record(
                            record, status="pull_request_ready", stage="lifecycle",
                            preview_data=preview_data, applied=applied, lifecycle=lifecycle,
                        )
                    else:
                        counts["legacy_deferred"] += 1
                        rollout_report.update_target_record(
                            record, status="deferred", stage="lifecycle",
                            diagnostic=f"lifecycle:RuntimeError:{str(lifecycle.get('outcome') or 'DEFERRED').upper()}",
                            preview_data=preview_data, applied=applied, lifecycle=lifecycle,
                        )
                else:
                    counts[f"legacy_{disposition}"] += 1
                    report_status = disposition if disposition in rollout_report.STATUSES else "failed"
                    diagnostic = (
                        _rollout_result_diagnostic(applied, repository, "apply_result")
                        if disposition == "failed" else None
                    )
                    rollout_report.update_target_record(
                        record, status=report_status, stage="apply", diagnostic=diagnostic,
                        preview_data=preview_data, applied=applied,
                    )
            except Exception as error:
                counts["legacy_failed"] += 1
                diagnostic = _rollout_exception_diagnostic(error, repository, stage)
                diagnostics[diagnostic] = diagnostics.get(diagnostic, 0) + 1
                rollout_report.update_target_record(
                    record, status="failed", stage=stage, diagnostic=diagnostic,
                    preview_data=preview_data,
                )

        # A missing or blocked release pin defers only schema-v2 Template Update.
        if template_update_allowed:
            root = Path(source_root).resolve()
            for consumer in consumers:
                repository_id = consumer["repository_id"]
                repository = consumer["repository"]
                record = records_by_key[("schema_v2", repository)]
                policy = consumer.get("update_policy") or DEFAULT_UPDATE_POLICY
                if _is_self_adoption_target(repository):
                    self_adoption_verified = False
                    try:
                        self_adoption_read_token = mint_target_token(
                            app_id,
                            private_key,
                            installation_id,
                            repository_id,
                            {"metadata": "read", "contents": "read"},
                        )
                        self_adoption_verified = _self_adoption_provenance_is_current(
                            repository, self_adoption_read_token, source_commit, version
                        )
                    except Exception:
                        self_adoption_verified = False
                    if self_adoption_verified:
                        counts["no_change"] += 1
                        rollout_report.update_target_record(
                            record, status="no_change", stage="classification"
                        )
                    else:
                        counts["deferred"] += 1
                        counts["self_adoption_deferred"] += 1
                        diagnostics["SELF_ADOPTION_REQUIRES_GH021"] = (
                            diagnostics.get("SELF_ADOPTION_REQUIRES_GH021", 0) + 1
                        )
                        rollout_report.update_target_record(
                            record, status="deferred", stage="classification",
                            diagnostic="classification:RuntimeError:SELF_ADOPTION_REQUIRES_GH021",
                        )
                    continue
                if policy.get("enabled") is not True:
                    counts["policy_opt_out"] += 1
                    rollout_report.update_target_record(
                        record, status="policy_opt_out", stage="policy"
                    )
                    continue
                required_channel = (
                    "registered_migration"
                    if classification.get("classification") == "CONSUMER_PROTOCOL_SCHEMA_MIGRATION"
                    else "compatible"
                )
                if required_channel not in policy.get("update_channels", []):
                    counts["policy_restricted"] += 1
                    rollout_report.update_target_record(
                        record, status="policy_restricted", stage="policy",
                        diagnostic=f"policy:RuntimeError:UPDATE_CHANNEL_NOT_ENABLED",
                    )
                    continue
                stage = "preview"
                preview_data: dict[str, Any] = {}
                try:
                    preview_request = _request(
                        repository, f"bootstrap-rollout-{version}-{repository_id}-preview",
                        source_commit, "template_update_preview",
                    )
                    read_token = mint_target_token(
                        app_id, private_key, installation_id, repository_id,
                        {"metadata": "read", "contents": "read"},
                    )
                    child_token = mint_target_token(
                        app_id, private_key, installation_id, repository_id,
                        CHILD_READ_PERMISSIONS,
                    )
                    preview = _execute(
                        preview_request, target_token=read_token, child_token=child_token,
                        gateway_token=gateway_token, app_id=app_id,
                        installation_id=installation_id, repository_id=repository_id,
                        source_root=str(root), actor_id=actor_id, actor_login=actor_login,
                    )
                    preview_data = preview["data"]
                    if preview.get("status") != "ok" or preview_data.get("adoption_status") != "TEMPLATE_UPDATE_READY":
                        counts["deferred"] += 1
                        # Keep blocked plans actionable without exposing consumer identities,
                        # private paths, URLs, or credentials in the installation-wide summary.
                        diagnostic = _record_rollout_diagnostic(
                            diagnostics, preview, repository, "preview"
                        )
                        rollout_report.update_target_record(
                            record, status="deferred", stage="preview",
                            diagnostic=diagnostic, preview_data=preview_data,
                        )
                        continue
                    if preview_data.get("no_writes") is not True or preview_data.get("writes_performed") is not False:
                        raise RolloutError("PREVIEW_READ_ONLY_CONTRACT_VIOLATION")
                    base_sha = preview_data.get("destination_base_sha")
                    plan_digest = preview_data.get("plan_digest")
                    if not isinstance(base_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", base_sha):
                        raise RolloutError("PREVIEW_PLAN_BASE_SHA_INVALID")
                    if not isinstance(plan_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", plan_digest):
                        raise RolloutError("PREVIEW_PLAN_DIGEST_INVALID")
                    counts["preview_ready"] += 1
                    changed_paths = preview_data.get("changed_paths")
                    if not isinstance(changed_paths, list):
                        raise RolloutError("PREVIEW_CHANGED_PATHS_INVALID")
                    if not changed_paths:
                        counts["no_change"] += 1
                        rollout_report.update_target_record(
                            record, status="no_change", stage="complete", preview_data=preview_data
                        )
                        continue
                    if rollout_mode == "preview":
                        counts["preview_only"] += 1
                        rollout_report.update_target_record(
                            record, status="preview_ready", stage="preview", preview_data=preview_data
                        )
                        continue
                    binding = {
                        "destination_base_sha": preview_data.get("destination_base_sha"),
                        "plan_digest": preview_data.get("plan_digest"),
                        "idempotency_key": preview_data.get("idempotency_key"),
                    }
                    apply_request = _request(
                        repository, f"bootstrap-rollout-{version}-{repository_id}-apply",
                        source_commit, "template_update_apply", binding,
                    )
                    stage = "apply_token"
                    write_token = mint_target_token(
                        app_id, private_key, installation_id, repository_id,
                        {"metadata": "read", "contents": "write", "workflows": "write",
                         "issues": "write", "pull_requests": "write"},
                    )
                    stage = "apply"
                    applied = _execute(
                        apply_request, target_token=write_token, child_token=child_token,
                        gateway_token=gateway_token, app_id=app_id,
                        installation_id=installation_id, repository_id=repository_id,
                        source_root=str(root), actor_id=actor_id, actor_login=actor_login,
                    )
                    disposition = _apply_result_disposition(applied)
                    if disposition in {"updated", "no_change"}:
                        rollout_report.update_target_record(
                            record, status=disposition, stage="apply",
                            preview_data=preview_data, applied=applied,
                        )
                        stage = "lifecycle"
                        lifecycle = _reconcile_applied_pull_request(
                            repository, applied, target_token=write_token, source_commit=source_commit,
                            update_policy=policy,
                        )
                        if lifecycle["outcome"] == "merged":
                            counts["merged"] += 1
                            rollout_report.update_target_record(
                                record, status="merged", stage="lifecycle",
                                preview_data=preview_data, applied=applied, lifecycle=lifecycle,
                            )
                            stage = "branch_cleanup"
                            cleanup = _request_gateway_branch_cleanup(
                                consumer, lifecycle, target_token=write_token, gateway_token=gateway_token
                            )
                            if cleanup in {"gateway_request_created", "gateway_request_already_opened", "branch_already_absent"}:
                                counts["branch_cleanup_requested"] += 1
                                rollout_report.update_target_record(
                                    record, status="branch_cleanup_requested", stage="branch_cleanup",
                                    preview_data=preview_data, applied=applied, lifecycle=lifecycle,
                                )
                            else:
                                counts["deferred"] += 1
                                rollout_report.update_target_record(
                                    record, status="deferred", stage="branch_cleanup",
                                    diagnostic="branch_cleanup:RuntimeError:BRANCH_CLEANUP_REQUEST_FAILED",
                                    preview_data=preview_data, applied=applied, lifecycle=lifecycle,
                                )
                        elif lifecycle["outcome"] == "auto_merge_enabled":
                            counts["auto_merge_enabled"] += 1
                            rollout_report.update_target_record(
                                record, status="auto_merge_enabled", stage="lifecycle",
                                preview_data=preview_data, applied=applied, lifecycle=lifecycle,
                            )
                        elif lifecycle["outcome"] == "pull_request_ready":
                            counts["updated"] += 1
                            rollout_report.update_target_record(
                                record, status="pull_request_ready", stage="lifecycle",
                                preview_data=preview_data, applied=applied, lifecycle=lifecycle,
                            )
                        elif lifecycle["outcome"] in {"deferred", "closed_unmerged"}:
                            counts["deferred"] += 1
                            rollout_report.update_target_record(
                                record, status="deferred", stage="lifecycle",
                                diagnostic=f"lifecycle:RuntimeError:{str(lifecycle.get('outcome') or 'DEFERRED').upper()}",
                                preview_data=preview_data, applied=applied, lifecycle=lifecycle,
                            )
                        else:
                            counts[disposition] += 1
                            rollout_report.update_target_record(
                                record, status="failed", stage="lifecycle",
                                diagnostic="lifecycle:RuntimeError:LIFECYCLE_OUTCOME_UNRECOGNIZED",
                                preview_data=preview_data, applied=applied, lifecycle=lifecycle,
                            )
                    else:
                        counts[disposition] += 1
                        diagnostic = (
                            _record_rollout_diagnostic(diagnostics, applied, repository, "apply_result")
                            if disposition == "failed" else None
                        )
                        report_status = disposition if disposition in rollout_report.STATUSES else "deferred"
                        rollout_report.update_target_record(
                            record, status=report_status, stage="apply", diagnostic=diagnostic,
                            preview_data=preview_data, applied=applied,
                        )
                except Exception as error:
                    counts["failed"] += 1
                    diagnostic = _rollout_exception_diagnostic(error, repository, stage)
                    diagnostics[diagnostic] = diagnostics.get(diagnostic, 0) + 1
                    rollout_report.update_target_record(
                        record, status="failed", stage=stage, diagnostic=diagnostic,
                        preview_data=preview_data,
                    )
        else:
            if classification.get("consumer_update_required") is True or classification.get("blocked") is True:
                counts["deferred"] += len(consumers)
                for consumer in consumers:
                    record = records_by_key[("schema_v2", consumer["repository"])]
                    rollout_report.update_target_record(
                        record, status="deferred", stage="classification",
                        diagnostic="classification:RuntimeError:TEMPLATE_UPDATE_SOURCE_NOT_READY",
                    )
            else:
                counts["no_change"] += len(consumers)
                for consumer in consumers:
                    record = records_by_key[("schema_v2", consumer["repository"])]
                    rollout_report.update_target_record(
                        record, status="no_change", stage="complete"
                    )

        _write_summary(counts, str(classification.get("classification")), str(version))
        report_status = "failed" if counts["failed"] or counts["legacy_failed"] else "completed"
        _write_rollout_report(
            records=records,
            counts=counts,
            classification=classification_name,
            version=str(version),
            source_commit=source_commit,
            rollout_mode=rollout_mode,
            inventory_complete=inventory_complete,
            status=report_status,
        )
        report_written = True
        print(json.dumps({
            "mode": rollout_mode,
            "scope_expanded": True,
            "rollout": counts,
            "diagnostics": diagnostics,
            "classification": classification.get("classification"),
            "version": version,
            "diagnostics": diagnostics,
        }, sort_keys=True))
        return 1 if counts["failed"] or counts["legacy_failed"] else 0
    except (RolloutError, ReconcileError, OSError, ValueError, TypeError) as error:
        print(f"Bootstrap consumer rollout failed closed: {error}", file=sys.stderr)
        if not report_written:
            try:
                _write_rollout_report(
                    records=records,
                    counts=counts,
                    classification=classification_name,
                    version=str(version),
                    source_commit=source_commit,
                    rollout_mode=rollout_mode,
                    inventory_complete=inventory_complete,
                    status="failed",
                )
            except Exception as report_error:
                print(
                    f"Bootstrap consumer rollout report failed closed: {report_error}",
                    file=sys.stderr,
                )
        return 1


if __name__ == "__main__":
    raise SystemExit(run())
