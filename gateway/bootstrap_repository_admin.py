"""Read-only, exact-target repository-administration audit after a merged Bootstrap PR."""
from __future__ import annotations

import ast
import base64
import hashlib
import json
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

from .api_executor import GitHubAPIError, _result


def _failure_state(exc: Exception) -> str:
    if isinstance(exc, GitHubAPIError) and exc.status in {401, 403}:
        return "FORBIDDEN"
    return "UNKNOWN"


def _decode_contents_api_text(response: dict[str, Any], path: str) -> str:
    """Decode GitHub Contents API base64, allowing its ASCII line wrapping."""
    if response.get("encoding") != "base64" or not isinstance(response.get("content"), str):
        raise ValueError(f"{path} response did not contain base64 content")
    encoded = response["content"]
    for whitespace in (" ", chr(9), chr(13), chr(10)):
        encoded = encoded.replace(whitespace, "")
    return base64.b64decode(encoded, validate=True).decode("utf-8")


def _audit_result(request: Any, state: str, data: dict[str, Any]) -> dict[str, Any]:
    params = request.params
    idempotency_payload = (
        f"{request.repository.casefold()}|{data.get('target_repository_id')}|{request.request_id}|"
        f"{params.get('merged_pr_number')}|{params.get('merge_sha')}"
    ).encode("utf-8")
    audit_status = (
        "OBSERVED" if state in {"MATCH", "NEEDS_UPDATE"}
        else "NOT_CONFIGURED" if state == "NOT_CONFIGURED"
        else state
    )
    payload = {
        "mode": "repository_admin_audit",
        "status": state,
        "audit_status": audit_status,
        "request_id": request.request_id,
        "idempotency_key": hashlib.sha256(idempotency_payload).hexdigest(),
        "observed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        **data,
    }
    return _result("bootstrap.adoption", "ok", payload)


def _branch_enforcement_observation(
    client: Any,
    *,
    repository: str,
    repository_id: int,
    target_info: dict[str, Any],
    default_branch: str,
    merge_sha: str,
    rulesets: list[dict[str, Any]],
) -> dict[str, Any]:
    from .bootstrap_repository_admin_apply import (
        BOOTSTRAP_RULESET_SOURCE_SHA,
        BRANCH_NAME_PATTERN,
        BRANCH_NAME_VALIDATOR_PATTERN,
        BRANCH_NAME_POLICY_WORKFLOW_BLOB_SHA,
        BRANCH_NAME_POLICY_VALIDATOR_BLOB_SHA,
        BRANCH_RULESET_NAME,
        branch_name_metadata_supported,
    )

    capability = branch_name_metadata_supported(client, target_info)
    mode = capability.get("mode")
    if mode == "UNKNOWN":
        return {
            "mode": mode,
            "status": "UNKNOWN",
            "reason": capability.get("reason"),
            "pre_create_blocking": False,
        }

    if mode == "RULESET":
        existing = [item for item in rulesets if item.get("name") == BRANCH_RULESET_NAME]
        if len(existing) != 1:
            return {
                "mode": mode,
                "status": "NOT_CONFIGURED" if not existing else "CONFLICT",
                "reason": "CANONICAL_BRANCH_RULESET_MISSING_OR_AMBIGUOUS",
                "pre_create_blocking": True,
            }
        ruleset_id = existing[0].get("id")
        if type(ruleset_id) is not int or ruleset_id <= 0:
            return {
                "mode": mode,
                "status": "UNKNOWN",
                "reason": "CANONICAL_BRANCH_RULESET_ID_INVALID",
                "pre_create_blocking": True,
            }
        detail = client.get(f"/repos/{repository}/rulesets/{ruleset_id}")
        expected = {
            "name": BRANCH_RULESET_NAME,
            "target": "branch",
            "enforcement": "active",
            "conditions": {"ref_name": {"include": ["~ALL"], "exclude": []}},
            "rules": [{
                "type": "branch_name_pattern",
                "parameters": {
                    "name": "Canonical Bootstrap branch names",
                    "negate": False,
                    "operator": "regex",
                    "pattern": BRANCH_NAME_PATTERN,
                },
            }],
            "bypass_actors": [],
        }
        matches = all(detail.get(key) == value for key, value in expected.items())
        return {
            "mode": mode,
            "status": "RULESET_VERIFIED" if matches else "CONFLICT",
            "reason": capability.get("reason") if matches else "CANONICAL_BRANCH_RULESET_READBACK_MISMATCH",
            "pre_create_blocking": True,
            "ruleset_id": ruleset_id,
            "ruleset_readback_verified": matches,
            "ruleset": detail,
        }

    if mode != "POST_CREATE_CLEANUP":
        return {
            "mode": "UNKNOWN",
            "status": "UNKNOWN",
            "reason": "BRANCH_ENFORCEMENT_MODE_UNSUPPORTED",
            "pre_create_blocking": False,
        }

    workflow_path = ".github/workflows/branch-name-enforcement.yml"
    validator_path = "scripts/enforce_branch_name.py"
    try:
        workflow_response = client.get(
            f"/repos/{repository}/contents/{workflow_path}?ref={merge_sha}"
        )
        validator_response = client.get(
            f"/repos/{repository}/contents/{validator_path}?ref={merge_sha}"
        )
        workflow_text = _decode_contents_api_text(workflow_response, workflow_path)
        validator_text = _decode_contents_api_text(validator_response, validator_path)
        validator_tree = ast.parse(validator_text, filename=validator_path)
    except Exception as exc:
        return {
            "mode": mode,
            "status": "NOT_CONFIGURED",
            "reason": "POST_CREATE_GUARD_FILES_UNAVAILABLE",
            "pre_create_blocking": False,
            "error_type": type(exc).__name__,
        }

    pattern_value = None
    valid_branch_function = None
    for node in validator_tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "BRANCH_NAME_RE":
                    value = node.value
                    if isinstance(value, ast.Call) and value.args:
                        pattern_value = ast.literal_eval(value.args[0])
        if isinstance(node, ast.FunctionDef) and node.name == "valid_branch_name":
            valid_branch_function = ast.get_source_segment(validator_text, node) or ""
    workflow_verified = all(token in workflow_text for token in (
        "name: Branch name enforcement",
        "on:",
        "create:",
        "permissions:",
        "contents: write",
        "persist-credentials: false",
        "python3 scripts/enforce_branch_name.py",
    ))
    validator_verified = (
        pattern_value == BRANCH_NAME_VALIDATOR_PATTERN
        and isinstance(valid_branch_function, str)
        and 'name == "main"' in valid_branch_function
        and "BRANCH_NAME_RE.fullmatch(name)" in valid_branch_function
    )
    pinned_blob_shas_verified = (
        workflow_response.get("sha") == BRANCH_NAME_POLICY_WORKFLOW_BLOB_SHA
        and validator_response.get("sha") == BRANCH_NAME_POLICY_VALIDATOR_BLOB_SHA
    )
    verified = workflow_verified and validator_verified and pinned_blob_shas_verified
    return {
        "mode": mode,
        "status": "POST_CREATE_CLEANUP_VERIFIED" if verified else "NOT_CONFIGURED",
        "reason": capability.get("reason") if verified else "POST_CREATE_GUARD_POLICY_MISMATCH",
        "pre_create_blocking": False,
        "post_create_cleanup_verified": verified,
        "pinned_source_commit": BOOTSTRAP_RULESET_SOURCE_SHA,
        "pinned_blob_shas_verified": pinned_blob_shas_verified,
        "verified_files": [
            {"path": workflow_path, "blob_sha": workflow_response.get("sha")},
            {"path": validator_path, "blob_sha": validator_response.get("sha")},
        ],
        "expected_branch_name_pattern": BRANCH_NAME_PATTERN,
        "observed_validator_pattern": pattern_value,
    }


def execute(
    request: Any,
    *,
    client: Any,
    target_info: dict[str, Any],
    repository_id: int,
    target_app_id: int | None,
    target_installation_id: int | None,
    gateway_sha: str | None = None,
) -> dict[str, Any]:
    """Verify a merged content PR, then read the exact target manifest and admin state.

    This operation is deliberately read-only. It never calls GH-024 and never writes
    repository settings, rulesets, branch protection, refs, or manifest contents.
    """
    repo_path = f"/repos/{request.repository}"
    if not isinstance(gateway_sha, str) or len(gateway_sha) != 40 or any(ch not in "0123456789abcdef" for ch in gateway_sha):
        return _audit_result(request, "UNKNOWN", {
            "reason": "GATEWAY_SOURCE_SHA_UNAVAILABLE",
            "target_repository": request.repository,
            "target_repository_id": repository_id,
        })
    target_name = str(target_info.get("full_name") or "")
    target_id = target_info.get("id")
    default_branch = target_info.get("default_branch")
    if (
        target_name.casefold() != request.repository.casefold()
        or type(target_id) is not int
        or target_id != repository_id
        or not isinstance(default_branch, str)
        or not default_branch
    ):
        return _audit_result(request, "UNKNOWN", {
            "reason": "TARGET_IDENTITY_MISMATCH",
            "target_repository": request.repository,
            "target_repository_id": repository_id,
        })

    if type(target_app_id) is not int or target_app_id <= 0 or type(target_installation_id) is not int or target_installation_id <= 0:
        return _audit_result(request, "UNKNOWN", {
            "reason": "TARGET_INSTALLATION_IDENTITY_UNAVAILABLE",
            "target_repository": target_name,
            "target_repository_id": repository_id,
        })
    # The target installation ID is supplied by the successful, repository-scoped
    # create-github-app-token step. GET /installation requires App JWT authentication,
    # not an installation token; attempting it with this client falsely classified
    # every valid target token as UNKNOWN. Permission failures are classified at the
    # exact repository reads below (rulesets, branch protection, contents, and PR).

    pr_number = request.params["merged_pr_number"]
    merge_sha = request.params["merge_sha"]
    try:
        pull = client.get(f"{repo_path}/pulls/{pr_number}")
        if not isinstance(pull, dict):
            raise ValueError("merged PR response is not an object")
        base = pull.get("base") if isinstance(pull.get("base"), dict) else {}
        base_repo = base.get("repo") if isinstance(base.get("repo"), dict) else {}
        if (
            pull.get("state") != "closed"
            or pull.get("merged") is not True
            or pull.get("merge_commit_sha") != merge_sha
            or base_repo.get("full_name", "").casefold() != request.repository.casefold()
            or not isinstance(base.get("ref"), str)
            or not base.get("ref")
        ):
            return _audit_result(request, "UNKNOWN", {
                "reason": "MERGED_PR_BINDING_MISMATCH",
                "target_repository": target_name,
                "target_repository_id": repository_id,
                "default_branch": default_branch,
                "merged_pr_base_branch": base.get("ref"),
                "merged_pr_number": pr_number,
                "expected_merge_sha": merge_sha,
                "observed_pr_state": pull.get("state"),
                "observed_merged": pull.get("merged"),
                "observed_merge_sha": pull.get("merge_commit_sha"),
                "observed_base_branch": base.get("ref"),
            })

        commit = client.get(f"{repo_path}/commits/{merge_sha}")
        if not isinstance(commit, dict) or commit.get("sha") != merge_sha:
            return _audit_result(request, "UNKNOWN", {
                "reason": "MERGE_COMMIT_READBACK_MISMATCH",
                "target_repository": target_name,
                "target_repository_id": repository_id,
                "merged_pr_number": pr_number,
                "merge_sha": merge_sha,
            })

        contents = client.get(
            f"{repo_path}/contents/bootstrap-manifest.json?ref={merge_sha}"
        )
        if not isinstance(contents, dict) or contents.get("encoding") != "base64":
            raise ValueError("target manifest content response is incomplete")
        encoded = contents.get("content")
        if not isinstance(encoded, str):
            raise ValueError("target manifest content is missing")
        manifest_bytes = base64.b64decode(encoded, validate=False)
        manifest = json.loads(manifest_bytes.decode("utf-8"))
        if (
            not isinstance(manifest, dict)
            or manifest.get("repository", "").casefold() != request.repository.casefold()
            or manifest.get("schema_version") != 2
        ):
            return _audit_result(request, "UNKNOWN", {
                "reason": "TARGET_MANIFEST_IDENTITY_OR_SCHEMA_MISMATCH",
                "target_repository": target_name,
                "target_repository_id": repository_id,
                "merged_pr_number": pr_number,
                "merge_sha": merge_sha,
            })

        observed_settings = {
            "allow_auto_merge": target_info.get("allow_auto_merge"),
            "delete_branch_on_merge": target_info.get("delete_branch_on_merge"),
            "allow_merge_commit": target_info.get("allow_merge_commit"),
            "allow_rebase_merge": target_info.get("allow_rebase_merge"),
            "allow_squash_merge": target_info.get("allow_squash_merge"),
        }
        rulesets = client.paginate(f"{repo_path}/rulesets?per_page=100")
        branch_enforcement = _branch_enforcement_observation(
            client,
            repository=request.repository,
            repository_id=repository_id,
            target_info=target_info,
            default_branch=default_branch,
            merge_sha=merge_sha,
            rulesets=rulesets,
        )
        active_rulesets = [
            {
                "id": item.get("id"),
                "name": item.get("name"),
                "target": item.get("target"),
                "enforcement": item.get("enforcement"),
                "conditions": item.get("conditions"),
                "rules": item.get("rules"),
            }
            for item in rulesets
            if item.get("enforcement") == "active"
        ]
        rulesets_sha256 = hashlib.sha256(
            json.dumps(rulesets, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        branch_protection = None
        branch_protection_state = "CONFIGURED"
        try:
            branch_protection = client.get(
                f"{repo_path}/branches/{quote(default_branch, safe='')}/protection"
            )
        except GitHubAPIError as exc:
            if exc.status == 404:
                branch_protection_state = "NOT_CONFIGURED"
            else:
                raise

    except Exception as exc:
        state = _failure_state(exc)
        return _audit_result(request, state, {
            "reason": "ADMINISTRATION_READ_FAILED",
            "target_repository": target_name,
            "target_repository_id": repository_id,
            "merged_pr_number": pr_number,
            "merge_sha": merge_sha,
            "error_type": type(exc).__name__,
        })

    admin = manifest.get("repository_administration")
    evidence = {
        "target_repository": target_name,
        "target_repository_id": repository_id,
        "default_branch": default_branch,
        "merged_pr_number": pr_number,
        "merged_pr_base_branch": base.get("ref"),
        "merge_sha": merge_sha,
        "manifest_blob_sha": contents.get("sha"),
        "gateway_sha": gateway_sha,
        "rulesets_sha256": rulesets_sha256,
        "rulesets": "PRESERVED",
        "branch_protection_state": branch_protection_state,
        "branch_enforcement": branch_enforcement,
        "settings": observed_settings,
        "file_sync_status": "MERGED_VERIFIED",
        "observed": {
            "settings": observed_settings,
            "active_rulesets": active_rulesets,
            "branch_protection_state": branch_protection_state,
            "branch_protection": branch_protection,
            "branch_enforcement": branch_enforcement,
        },
    }
    required_observations = (
        observed_settings["allow_auto_merge"],
        observed_settings["delete_branch_on_merge"],
        observed_settings["allow_merge_commit"],
        observed_settings["allow_rebase_merge"],
        observed_settings["allow_squash_merge"],
    )
    if any(type(value) is not bool for value in required_observations):
        return _audit_result(request, "UNKNOWN", {
            **evidence,
            "reason": "INCOMPLETE_REPOSITORY_SETTINGS_READ",
            "desired": admin.get("desired") if isinstance(admin, dict) else None,
            "administration_status": "UNKNOWN",
        })

    if not isinstance(admin, dict) or not isinstance(admin.get("desired"), dict):
        return _audit_result(request, "NOT_CONFIGURED", {
            **evidence,
            "reason": "LEGACY_MANIFEST_HAS_NO_REPOSITORY_ADMINISTRATION_CONTRACT",
            "desired": None,
            "administration_status": "NOT_CONFIGURED",
        })

    desired = admin["desired"]
    expected_auto_merge = desired.get("allow_auto_merge")
    expected_delete_branch = desired.get("delete_branch_on_merge")
    if type(expected_auto_merge) is not bool or type(expected_delete_branch) is not bool:
        return _audit_result(request, "UNKNOWN", {
            **evidence,
            "reason": "INVALID_ADMINISTRATION_DESIRED_STATE",
            "desired": desired,
            "administration_status": "UNKNOWN",
        })

    required_observations = (
        observed_settings["allow_auto_merge"],
        observed_settings["delete_branch_on_merge"],
        observed_settings["allow_merge_commit"],
        observed_settings["allow_rebase_merge"],
        observed_settings["allow_squash_merge"],
    )
    if any(type(value) is not bool for value in required_observations):
        return _audit_result(request, "UNKNOWN", {
            **evidence,
            "reason": "INCOMPLETE_REPOSITORY_SETTINGS_READ",
            "desired": desired,
            "administration_status": "UNKNOWN",
        })

    if branch_enforcement.get("status") == "UNKNOWN":
        return _audit_result(request, "UNKNOWN", {
            **evidence,
            "reason": "BRANCH_ENFORCEMENT_CAPABILITY_OR_STATE_UNKNOWN",
            "desired": desired,
            "administration_status": "UNKNOWN",
        })
    matches = {
        "allow_auto_merge": observed_settings["allow_auto_merge"] is expected_auto_merge,
        "delete_branch_on_merge": observed_settings["delete_branch_on_merge"] is expected_delete_branch,
        "branch_enforcement": branch_enforcement.get("status") in {"RULESET_VERIFIED", "POST_CREATE_CLEANUP_VERIFIED"},
    }
    state = "MATCH" if all(matches.values()) else "NEEDS_UPDATE"
    return _audit_result(request, state, {
        **evidence,
        "desired": {
            "allow_auto_merge": expected_auto_merge,
            "delete_branch_on_merge": expected_delete_branch,
            "merge_methods": desired.get("merge_methods", "PRESERVE_EXISTING"),
            "rulesets": desired.get("rulesets", "PRESERVE_EXISTING"),
        },
        "comparison": matches,
        "administration_status": state,
        "mutation_performed": False,
        "gh024_requested": False,
    })
