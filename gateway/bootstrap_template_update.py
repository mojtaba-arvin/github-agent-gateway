"""Gateway-owned execution adapter for the Bootstrap schema-v2 Template Update API."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any

from .api_contract import BOOTSTRAP_SOURCE_REPOSITORY, BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS
from .bootstrap_adoption import (
    BootstrapAdapterError,
    _adapter_error,
    _actor_commit_identity,
    _bootstrap_client_context,
    _compact_preview,
    _build_child_result,
    _git,
    _preview_target_context,
)
from .task import TaskError

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


def _compact_plan(preview: dict[str, Any]) -> dict[str, Any]:
    plan = preview.get("plan") if isinstance(preview.get("plan"), dict) else {}
    keys = (
        "default_branch", "destination_base_sha", "summary", "conflicts",
        "manifest_update", "gateway_child_validation", "existing_pr",
    )
    compact = {key: plan[key] for key in keys if key in plan}
    compact.update(_compact_preview(plan))
    # The digest must survive the outer Issue-comment size limit. Put it inside
    # the compact plan (whose keys serialize before the large optional details)
    # as well as retaining the top-level binding in the result.
    plan_digest = preview.get("plan_digest") or plan.get("plan_id") or plan.get("composite_plan_digest")
    if isinstance(plan_digest, str) and DIGEST_RE.fullmatch(plan_digest):
        compact["plan_digest"] = plan_digest

    raw_decisions = compact.get("file_decisions", [])
    if isinstance(raw_decisions, list):
        changed_decisions = [
            item for item in raw_decisions
            if isinstance(item, dict) and item.get("decision") not in {"NOOP", "PRESERVE"}
        ]
        compact["file_decision_summary"] = {
            "total": len(raw_decisions),
            "changed_or_conflicting": len(changed_decisions),
            "conflicts": sum(item.get("decision") == "CONFLICT" for item in raw_decisions if isinstance(item, dict)),
            "updates": sum(item.get("decision") == "UPDATE" for item in raw_decisions if isinstance(item, dict)),
            "adds": sum(item.get("decision") == "ADD" for item in raw_decisions if isinstance(item, dict)),
            "preserved": len({item.get("path") for item in raw_decisions if isinstance(item, dict) and item.get("decision") == "PRESERVE"} | set(compact.get("preserved_destination_paths", []))),
            "noops": sum(item.get("decision") == "NOOP" for item in raw_decisions if isinstance(item, dict)),
        }
        compact["file_decisions"] = [
            {
                key: item[key] for key in (
                    "path", "status", "decision", "reason",
                    "before_sha256", "after_sha256",
                ) if key in item
            }
            for item in changed_decisions
        ]
    compact["changed_paths"] = sorted(set(preview.get("changed_paths", [])))
    ownership = compact.get("file_ownership")
    if isinstance(ownership, dict):
        retained = set(compact["changed_paths"])
        retained.update(
            item.get("path") for item in compact.get("file_decisions", [])
            if isinstance(item, dict) and item.get("decision") == "CONFLICT"
        )
        compact["file_ownership"] = {
            path: value for path, value in ownership.items() if path in retained
        }
    # Keep all blocking conflicts intact; no compacting may hide a blocker.
    compact["conflicts"] = plan.get("conflicts", compact.get("conflicts", []))
    for key in ("source_verification", "destination_verification", "ownership"):
        compact.pop(key, None)
    return compact


def _result(operation: str, status: str, data: dict[str, Any]) -> dict[str, Any]:
    from .api_executor import _result as protocol_result
    return protocol_result(operation, status, data)


def execute(
    request: Any,
    *,
    target_app_token: str,
    child_app_token: str | None,
    gateway_token: str | None,
    target_app_id: int,
    target_installation_id: int,
    target_repository_id: int,
) -> dict[str, Any]:
    params = request.params
    mode = params.get("operation")
    source_commit = params.get("source_commit")
    if mode not in {"template_update_preview", "template_update_apply"}:
        raise TaskError("unsupported Gateway Template Update mode")
    if source_commit not in BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS:
        raise TaskError("request does not match the Gateway-approved immutable Template Update source revision")
    if not isinstance(target_app_token, str) or not target_app_token:
        raise TaskError("the target-scoped Gateway App installation token is unavailable")
    if (
        not isinstance(child_app_token, str) or not child_app_token
        or child_app_token == target_app_token
        or os.environ.get("GATEWAY_CHILD_APP_TOKEN") != child_app_token
    ):
        raise TaskError("a separately minted read-only target App token is required for Gateway Child execution")
    if os.environ.get("GH_APP_TOKEN") != target_app_token or os.environ.get("GH_TOKEN") != target_app_token:
        raise TaskError("Bootstrap GitHub API authentication must use the exact target-scoped App Installation Token")
    if (
        type(target_app_id) is not int or target_app_id <= 0
        or type(target_installation_id) is not int or target_installation_id <= 0
        or type(target_repository_id) is not int or target_repository_id <= 0
    ):
        raise TaskError("the protected App token-mint identity or exact target repository ID is unavailable")

    root_value = os.environ.get("BOOTSTRAP_SOURCE_ROOT")
    if not root_value:
        raise BootstrapAdapterError(
            "SOURCE_VALIDATION_FAILED", "bootstrap_source_preflight",
            "Pinned Bootstrap source checkout is unavailable.", error_code="SOURCE_CHECKOUT_INVALID",
        )
    root = Path(root_value).resolve()
    if not root.is_dir() or not SHA_RE.fullmatch(str(source_commit)):
        raise BootstrapAdapterError(
            "SOURCE_VALIDATION_FAILED", "bootstrap_source_preflight",
            "Pinned Bootstrap source identity is invalid.", error_code="SOURCE_CHECKOUT_INVALID",
        )
    if _git(root, "rev-parse", "HEAD") != source_commit:
        raise BootstrapAdapterError(
            "SOURCE_VALIDATION_FAILED", "bootstrap_source_preflight",
            "Bootstrap checkout does not match the requested immutable source commit.",
            error_code="SOURCE_CHECKOUT_INVALID",
        )
    remote = _git(root, "remote", "get-url", "origin").removesuffix(".git").lower()
    if remote not in {
        "https://github.com/mojtaba-arvin/github-repository-bootstrap",
        "git@github.com:mojtaba-arvin/github-repository-bootstrap",
    }:
        raise BootstrapAdapterError(
            "SOURCE_VALIDATION_FAILED", "bootstrap_source_preflight",
            "Bootstrap source checkout is not the fixed canonical repository.",
            error_code="SOURCE_CHECKOUT_INVALID",
        )

    scripts = root / "scripts"
    adoption_scripts = scripts / "github-repository-bootstrap"
    required_files = (
        "adoption.py",
        "adoption_contract.py",
        "template_update.py",
        "template_update_contract.py",
        "github_api_client.py",
    )
    if any(not (adoption_scripts / name).is_file() for name in required_files):
        raise BootstrapAdapterError(
            "SOURCE_CONTRACT_FAILED", "bootstrap_source_preflight",
            "Pinned Bootstrap source is missing a required Template Update contract file.",
            error_code="SOURCE_CONTRACT_MISSING",
        )
    sys.path.insert(0, str(scripts))
    sys.path.insert(0, str(adoption_scripts))

    try:
        from github_api_client import current_github_api_client
        from template_update_contract import apply_template_update, preview_template_update
    except Exception as exc:
        failure = _adapter_error(exc, "template_update_import")
        return _result("bootstrap.adoption", "error", {
            "adoption_status": "TEMPLATE_UPDATE_SOURCE_CONTRACT_FAILED",
            "error_category": failure.category,
            "error_code": failure.error_code,
            "stage": failure.stage,
            "summary": failure.summary,
            "source_commit": source_commit,
            "no_writes": True,
            "writes_performed": False,
        })

    try:
        with _bootstrap_client_context(adoption_scripts, target_app_token, request.repository, gateway_token) as client:
            if client is None:
                client = current_github_api_client()
            if client is None:
                raise TaskError("the injected target-scoped GitHub API client is unavailable")
            child_result = _build_child_result(
                request, root, gateway_token, target_app_token, child_app_token,
                target_app_id, target_installation_id, target_repository_id,
            )
            preview = preview_template_update(
                target_repository=request.repository,
                source_commit=source_commit,
                source_root=root,
                github_api_client=client,
                gateway_child_result=child_result,
                existing_pr_context=params.get("existing_pr"),
            )
            if not isinstance(preview, dict):
                raise TaskError("Bootstrap Template Update Preview returned an invalid result")
            if preview.get("status") != "READY":
                return _result("bootstrap.adoption", "error", {
                    "adoption_status": preview.get("status", "PREVIEW_FAILED"),
                    "template_update_mode": "preview" if mode == "template_update_preview" else "apply_preflight",
                    "repository": request.repository,
                    "source_commit": source_commit,
                    "destination_base_sha": preview.get("destination_base_sha"),
                    "plan": _compact_plan(preview),
                    "no_writes": True,
                    "writes_performed": False,
                })
            if preview.get("no_writes") is not True or preview.get("writes_performed") is not False:
                raise TaskError("Bootstrap Template Update Preview violated its read-only contract")
            plan = preview.get("plan")
            if not isinstance(plan, dict) or plan.get("status") != "READY":
                raise TaskError("Bootstrap Template Update Preview did not return a READY composite plan")
            existing_pr_context = params.get("existing_pr")
            if existing_pr_context is not None:
                binding = plan.get("existing_pr")
                if not isinstance(binding, dict) or any(
                    binding.get(key) != existing_pr_context.get(key)
                    for key in ("pull_request_number", "tracking_issue_number", "head_branch", "head_sha")
                ):
                    raise TaskError("Bootstrap Preview did not preserve the exact existing PR/Issue/branch/head binding")
            default_branch, child_base_sha = _preview_target_context(plan, child_result, request.repository)
            destination_base_sha = preview.get("destination_base_sha")
            if not isinstance(destination_base_sha, str) or destination_base_sha != child_base_sha:
                raise TaskError("Template Update Preview base SHA differs from the verified Gateway Child target")
            plan_digest = preview.get("plan_digest")
            idempotency_key = preview.get("idempotency_key")
            if not isinstance(plan_digest, str) or not DIGEST_RE.fullmatch(plan_digest):
                raise TaskError("Template Update Preview did not return a canonical SHA-256 plan digest")
            if not isinstance(idempotency_key, str) or not re.fullmatch(r"template-update-v1:[0-9a-f]{64}", idempotency_key):
                raise TaskError("Template Update Preview did not return a payload-bound idempotency key")

            if mode == "template_update_preview":
                return _result("bootstrap.adoption", "ok", {
                    "adoption_status": "TEMPLATE_UPDATE_READY",
                    "template_update_mode": "preview",
                    "repository": request.repository,
                    "source_repository": BOOTSTRAP_SOURCE_REPOSITORY,
                    "source_commit": source_commit,
                    "default_branch": default_branch,
                    "destination_base_sha": destination_base_sha,
                    "plan_digest": plan_digest,
                    "idempotency_key": idempotency_key,
                    "changed_paths": preview.get("changed_paths", []),
                    "plan": _compact_plan(preview),
                    "no_writes": True,
                    "writes_performed": False,
                })

            if params.get("destination_base_sha") != destination_base_sha:
                return _result("bootstrap.adoption", "error", {
                    "adoption_status": "STALE_DESTINATION",
                    "expected_destination_base_sha": params.get("destination_base_sha"),
                    "actual_destination_base_sha": destination_base_sha,
                    "no_writes": True,
                    "writes_performed": False,
                })
            if params.get("plan_digest") != plan_digest:
                return _result("bootstrap.adoption", "error", {
                    "adoption_status": "STALE_PLAN",
                    "expected_plan_digest": params.get("plan_digest"),
                    "actual_plan_digest": plan_digest,
                    "no_writes": True,
                    "writes_performed": False,
                })
            if params.get("idempotency_key") != idempotency_key:
                return _result("bootstrap.adoption", "error", {
                    "adoption_status": "IDEMPOTENCY_KEY_MISMATCH",
                    "no_writes": True,
                    "writes_performed": False,
                })
            commit_identity = _actor_commit_identity()
            if commit_identity is None:
                return _result("bootstrap.adoption", "error", {
                    "adoption_status": "COMMIT_IDENTITY_UNAVAILABLE",
                    "error_category": "ACTOR_NOT_CONFIGURED",
                    "error_code": "COMMIT_IDENTITY_UNAVAILABLE",
                    "stage": "template_update_apply_preflight",
                    "summary": "The authenticated Gateway actor has no trusted commit identity mapping.",
                    "repository": request.repository,
                    "source_commit": source_commit,
                    "no_writes": True,
                    "writes_performed": False,
                })
            try:
                applied = apply_template_update(
                    preview,
                    idempotency_key=idempotency_key,
                    source_root=root,
                    github_api_client=client,
                    gateway_child_result=child_result,
                    commit_identity=commit_identity,
                )
            except Exception as exc:
                failure = _adapter_error(exc, "template_update_apply")
                return _result("bootstrap.adoption", "partial", {
                    "adoption_status": "PARTIAL",
                    "error_category": failure.category,
                    "error_code": failure.error_code,
                    "stage": failure.stage,
                    "summary": failure.summary,
                    "repository": request.repository,
                    "source_commit": source_commit,
                    "destination_base_sha": destination_base_sha,
                    "plan_digest": plan_digest,
                    "idempotency_key": idempotency_key,
                    "reconciliation_required": True,
                    "writes_may_have_occurred": True,
                })

            status = applied.get("status") if isinstance(applied, dict) else None
            if status in {"PULL_REQUEST_CREATED", "EXISTING_PR", "EXISTING_PR_UPDATED", "EXISTING_PR_ALREADY_UPDATED"}:
                replay = status == "EXISTING_PR_ALREADY_UPDATED"
                return _result("bootstrap.adoption", "ok", {
                    "adoption_status": status,
                    "template_update_mode": "apply",
                    "repository": request.repository,
                    "source_repository": BOOTSTRAP_SOURCE_REPOSITORY,
                    "source_commit": source_commit,
                    "destination_base_sha": destination_base_sha,
                    "plan_digest": plan_digest,
                    "idempotency_key": idempotency_key,
                    "pull_request_number": applied.get("pull_request_number"),
                    "pull_request_url": applied.get("pull_request_url"),
                    "head_sha": applied.get("head_sha"),
                    "verified_paths": applied.get("verified_paths", []),
                    "read_back_verified": not replay,
                    "previous_apply_verified": replay,
                    "idempotent_replay": replay,
                    "no_writes": applied.get("no_writes") is True,
                    "writes_performed": applied.get("writes_performed") is True,
                    "apply_result": applied.get("result"),
                })
            if status == "NOOP":
                return _result("bootstrap.adoption", "ok", {
                    "adoption_status": "NOOP",
                    "template_update_mode": "apply",
                    "repository": request.repository,
                    "source_commit": source_commit,
                    "destination_base_sha": destination_base_sha,
                    "plan_digest": plan_digest,
                    "idempotency_key": idempotency_key,
                    "no_writes": True,
                    "writes_performed": False,
                })
            if status in {"STALE_PREVIEW", "STALE_DESTINATION", "BLOCKED"}:
                return _result("bootstrap.adoption", "error", {
                    "adoption_status": status,
                    "repository": request.repository,
                    "source_commit": source_commit,
                    "destination_base_sha": destination_base_sha,
                    "plan_digest": plan_digest,
                    "no_writes": True,
                    "writes_performed": False,
                })
            return _result("bootstrap.adoption", "partial", {
                "adoption_status": "PARTIAL",
                "error_category": "APPLY_RESULT_UNCLASSIFIED",
                "error_code": "APPLY_RESULT_UNCLASSIFIED",
                "stage": "template_update_apply_result",
                "repository": request.repository,
                "source_commit": source_commit,
                "destination_base_sha": destination_base_sha,
                "plan_digest": plan_digest,
                "idempotency_key": idempotency_key,
                "reconciliation_required": True,
                "writes_may_have_occurred": True,
            })
    except BootstrapAdapterError as exc:
        failure = _adapter_error(exc, "template_update_preview")
        return _result("bootstrap.adoption", "error", {
            "adoption_status": "GATEWAY_CHILD_QUALIFICATION_FAILED",
            "error_category": failure.category,
            "error_code": failure.error_code,
            "stage": failure.stage,
            "retryable": failure.retryable,
            "summary": failure.summary,
            "source_commit": source_commit,
            "no_writes": True,
            "writes_performed": False,
        })
    except Exception as exc:
        failure = _adapter_error(exc, "template_update_preview")
        return _result("bootstrap.adoption", "error", {
            "adoption_status": "TEMPLATE_UPDATE_PREVIEW_FAILED",
            "error_category": failure.category,
            "error_code": failure.error_code,
            "stage": failure.stage,
            "retryable": failure.retryable,
            "summary": failure.summary,
            "source_commit": source_commit,
            "no_writes": True,
            "writes_performed": False,
        })
