from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

from gateway.api_executor import GitHubClient
from gateway.bootstrap_repository_admin_apply import (
    BRANCH_NAME_PATTERN,
    execute as apply_branch_ruleset,
    branch_name_metadata_supported,
    verify_initialization_pr,
    verify_initiating_admin,
    verify_post_create_guard,
)


def _write_outputs(values: dict[str, Any]) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    with Path(path).open("a", encoding="utf-8") as output:
        for key, value in values.items():
            safe = str(value).replace("\r", " ").replace("\n", " ")
            output.write(f"{key}={safe}\n")


def _read_json(path: str) -> dict[str, Any]:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return value


def prepare() -> int:
    request_text = Path(os.environ.get("REQUEST_FILE", "gateway-request.txt")).read_text(encoding="utf-8")
    result = _read_json(os.environ.get("RESULT_FILE", "gateway-result.json"))
    expected_operation = os.environ.get("REQUEST_OPERATION", "")
    expected_mode = os.environ.get("BOOTSTRAP_MODE", "")
    expected_apply = expected_operation == "bootstrap.adoption" and expected_mode == "apply"
    try:
        request_body = request_text.split("\\n", 1)[1] if request_text.startswith("gateway-request:v1") else request_text
        request = json.loads(request_body)
    except Exception:
        _write_outputs({
            "required": "true" if expected_apply else "false",
            "prepare_error": "REQUEST_PARSE_FAILED",
        })
        return 0
    params = request.get("params") if isinstance(request.get("params"), dict) else {}
    if request.get("operation") != "bootstrap.adoption" or params.get("operation") != "apply":
        if expected_apply:
            _write_outputs({"required": "true", "prepare_error": "REQUEST_OPERATION_MISMATCH"})
        else:
            _write_outputs({"required": "false"})
        return 0
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    adoption_status = data.get("adoption_status")
    if result.get("status") != "ok" or adoption_status not in {"PULL_REQUEST_CREATED", "EXISTING_PR"}:
        _write_outputs({"required": "false"})
        return 0
    applied = data.get("apply_result") if isinstance(data.get("apply_result"), dict) else {}
    pr_number = applied.get("pull_request_number")
    head_sha = applied.get("head_sha")
    valid_pr = type(pr_number) is int and pr_number > 0
    valid_sha = isinstance(head_sha, str) and re.fullmatch(r"[0-9a-f]{40}", head_sha) is not None
    _write_outputs({
        "required": "true",
        "pr_number": pr_number if valid_pr else "",
        "head_sha": head_sha if valid_sha else "",
        "prepare_error": "" if valid_pr and valid_sha else "INITIALIZATION_PR_BINDING_MISSING",
    })
    return 0


def verify() -> int:
    repository = os.environ.get("TARGET_REPOSITORY", "")
    actor_login = os.environ.get("ACTOR_LOGIN", "")
    token = os.environ.get("GATEWAY_INITIALIZATION_TOKEN", "")
    try:
        actor_id = int(os.environ.get("ACTOR_ID", "0"))
        pr_number = int(os.environ.get("PR_NUMBER", "0"))
        head_sha = os.environ.get("HEAD_SHA", "")
        if not token:
            raise ValueError("initialization read token is unavailable")
        client = GitHubClient(token)
        target = client.get(f"/repos/{repository}")
        repository_id = target.get("id") if isinstance(target, dict) else None
        default_branch = target.get("default_branch") if isinstance(target, dict) else None
        if type(repository_id) is not int or repository_id <= 0 or not isinstance(default_branch, str) or not default_branch:
            raise ValueError("target repository identity or default branch is unavailable")
        client.expected_repository_id = repository_id
        enforcement = branch_name_metadata_supported(client, target)
        verify_initiating_admin(
            client, repository=repository, repository_id=repository_id,
            actor_id=actor_id, actor_login=actor_login,
        )
        for attempt in range(60):
            gate = verify_initialization_pr(
                client, repository=repository, repository_id=repository_id,
                default_branch=default_branch, pr_number=pr_number,
                expected_head_sha=head_sha, branch_name_pattern=BRANCH_NAME_PATTERN,
            )
            if gate.get("status") == "VERIFIED":
                _write_outputs({
                    "verified": "true",
                    "status": "VERIFIED",
                    "pr_number": pr_number,
                    "head_sha": head_sha,
                    "default_branch": default_branch,
                    "repository_id": repository_id,
                    "enforcement_mode": enforcement["mode"],
                    "enforcement_mode_reason": enforcement["reason"],
                    "reason": "",
                })
                return 0
            if gate.get("status") != "PENDING":
                raise ValueError("exact initialization PR gate could not be verified")
            if attempt < 59:
                time.sleep(10)
        _write_outputs({
            "verified": "false",
            "status": "PENDING",
            "pr_number": pr_number,
            "head_sha": head_sha,
            "default_branch": default_branch,
            "repository_id": repository_id,
            "enforcement_mode": enforcement["mode"],
            "enforcement_mode_reason": enforcement["reason"],
            "reason": "EXACT_HEAD_PR_GATE_DID_NOT_COMPLETE_WITHIN_10_MINUTES",
        })
        return 0
    except Exception as exc:
        _write_outputs({
            "verified": "false",
            "status": "BLOCKED",
            "pr_number": os.environ.get("PR_NUMBER", ""),
            "head_sha": os.environ.get("HEAD_SHA", ""),
            "default_branch": "",
            "repository_id": "",
            "enforcement_mode": "UNKNOWN",
            "enforcement_mode_reason": "ENFORCEMENT_CAPABILITY_UNVERIFIED",
            "reason": " ".join(str(exc).split())[:300] or "INITIALIZATION_PR_GATE_VERIFICATION_FAILED",
        })
        return 0


def _merge_apply_result(result: dict[str, Any], apply_result: dict[str, Any]) -> None:
    data = result.setdefault("data", {})
    if not isinstance(data, dict):
        data = {}
        result["data"] = data
    previous_status = data.get("adoption_status")
    data["bootstrap_adoption_status"] = previous_status
    data["ruleset_apply"] = apply_result.get("data", {})
    data["ruleset_apply_errors"] = apply_result.get("errors", [])
    ruleset_data = apply_result.get("data") if isinstance(apply_result.get("data"), dict) else {}
    enforcement_mode = ruleset_data.get("enforcement_mode") or "RULESET"
    data["branch_enforcement_mode"] = enforcement_mode
    data["branch_enforcement_reason"] = os.environ.get("ENFORCEMENT_MODE_REASON", "")
    data["branch_enforcement_verified"] = (
        ruleset_data.get("ruleset_readback_verified") is True
        or ruleset_data.get("post_create_cleanup_verified") is True
    )
    data["ruleset_verified"] = ruleset_data.get("ruleset_readback_verified") is True
    data["post_create_cleanup_verified"] = ruleset_data.get("post_create_cleanup_verified") is True
    data["pre_create_blocking"] = enforcement_mode == "RULESET"
    data["ruleset_writes_performed"] = ruleset_data.get("writes_performed") is True
    data["installation_operational"] = False
    if apply_result.get("status") == "ok" and data["branch_enforcement_verified"]:
        data["adoption_status"] = "PULL_REQUEST_CREATED_BRANCH_ENFORCEMENT_VERIFIED"
        data["next_action"] = "merge_initialization_pr_then_run_post_merge_admin_audit"
        result["status"] = "ok"
    elif apply_result.get("status") == "partial":
        data["adoption_status"] = ruleset_data.get("adoption_status", "UNKNOWN_RULESET_STATE")
        data["reconciliation_required"] = True
        data["writes_may_have_occurred"] = data["ruleset_writes_performed"]
        result["status"] = "partial"
    else:
        data["adoption_status"] = ruleset_data.get("adoption_status", "BLOCKED_RULESET_NOT_CONFIGURED")
        data["reconciliation_required"] = False
        result["status"] = "error"
    existing_mutations = result.get("mutation_evidence")
    if not isinstance(existing_mutations, list):
        existing_mutations = []
    additional_mutations = apply_result.get("mutation_evidence")
    if isinstance(additional_mutations, list):
        result["mutation_evidence"] = existing_mutations + additional_mutations


def apply() -> int:
    result_path = Path(os.environ.get("RESULT_FILE", "gateway-result.json"))
    result = _read_json(str(result_path))
    verified = os.environ.get("PR_GATE_VERIFIED", "").lower() == "true"
    if not verified:
        gate_status = os.environ.get("PR_GATE_STATUS", "BLOCKED")
        reason = os.environ.get("PR_GATE_REASON", "INITIALIZATION_PR_GATE_NOT_VERIFIED")
        pending = gate_status == "PENDING"
        apply_result = {
            "operation": "bootstrap.adoption",
            "status": "partial" if pending else "error",
            "data": {
                "adoption_status": "INITIALIZATION_PR_GATE_PENDING" if pending else "BLOCKED_INITIALIZATION_PR_GATE",
                "enforcement_mode": os.environ.get("ENFORCEMENT_MODE", "UNKNOWN"),
                "reason": reason,
                "ruleset_name": "canonical-branch-naming",
                "writes_performed": False,
                "no_writes": True,
                "ruleset_readback_verified": False,
            },
            "errors": [{"code": reason}],
            "mutation_evidence": [],
        }
        _merge_apply_result(result, apply_result)
        result_path.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        return 0

    enforcement_mode = os.environ.get("ENFORCEMENT_MODE", "UNKNOWN")
    token = (
        os.environ.get("GATEWAY_RULESET_TOKEN", "")
        if enforcement_mode == "RULESET"
        else os.environ.get("GATEWAY_INITIALIZATION_TOKEN", "")
    )
    source_root = os.environ.get("BOOTSTRAP_RULESET_SOURCE_ROOT", "")
    if enforcement_mode not in {"RULESET", "POST_CREATE_CLEANUP"} or not token or not source_root or not Path(source_root).is_dir():
        apply_result = {
            "operation": "bootstrap.adoption",
            "status": "error",
            "data": {
                "adoption_status": "BLOCKED_ENFORCEMENT_TOKEN_OR_SOURCE_UNAVAILABLE",
                "enforcement_mode": enforcement_mode,
                "reason": "required target-scoped token or pinned Bootstrap source checkout is unavailable",
                "ruleset_name": "canonical-branch-naming",
                "writes_performed": False,
                "no_writes": True,
                "ruleset_readback_verified": False,
            },
            "errors": [{"code": "RULESET_TOKEN_OR_SOURCE_UNAVAILABLE"}],
            "mutation_evidence": [],
        }
        _merge_apply_result(result, apply_result)
        result_path.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        return 0

    try:
        repository = os.environ["TARGET_REPOSITORY"]
        actor_id = int(os.environ["ACTOR_ID"])
        actor_login = os.environ["ACTOR_LOGIN"]
        pr_number = int(os.environ["PR_NUMBER"])
        head_sha = os.environ["HEAD_SHA"]
        client = GitHubClient(token)
        target = client.get(f"/repos/{repository}")
        repository_id = target.get("id") if isinstance(target, dict) else None
        if type(repository_id) is not int or repository_id <= 0:
            raise ValueError("target repository ID is unavailable to the Ruleset token")
        client.expected_repository_id = repository_id
        if enforcement_mode == "POST_CREATE_CLEANUP":
            apply_result = verify_post_create_guard(
                client,
                repository=repository,
                repository_id=repository_id,
                actor_id=actor_id,
                actor_login=actor_login,
                pr_number=pr_number,
                expected_head_sha=head_sha,
                source_root=source_root,
            )
        else:
            apply_result = apply_branch_ruleset(
                client=client,
                repository=repository,
                repository_id=repository_id,
                actor_id=actor_id,
                actor_login=actor_login,
                pr_number=pr_number,
                expected_head_sha=head_sha,
                source_root=source_root,
            )
    except Exception as exc:
        apply_result = {
            "operation": "bootstrap.adoption",
            "status": "error",
            "data": {
                "adoption_status": "BLOCKED_RULESET_APPLY_EXECUTION",
                "enforcement_mode": enforcement_mode,
                "reason": " ".join(str(exc).split())[:300],
                "ruleset_name": "canonical-branch-naming",
                "writes_performed": False,
                "no_writes": True,
                "ruleset_readback_verified": False,
            },
            "errors": [{"code": "RULESET_APPLY_EXECUTION_FAILED"}],
            "mutation_evidence": [],
        }
    _merge_apply_result(result, apply_result)
    result_path.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("prepare", "verify", "apply"))
    args = parser.parse_args()
    if args.command == "prepare":
        return prepare()
    if args.command == "verify":
        return verify()
    return apply()


if __name__ == "__main__":
    raise SystemExit(main())
