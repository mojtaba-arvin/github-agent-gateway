"""Gateway adapter for the canonical, immutable Bootstrap adoption engine."""
from __future__ import annotations
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any
from .api_contract import BOOTSTRAP_SOURCE_COMMIT, BOOTSTRAP_SOURCE_REPOSITORY, GatewayRequest, TaskError
from .api_executor import _result

SOURCE_REPOSITORY = BOOTSTRAP_SOURCE_REPOSITORY
SHA_RE = re.compile(r"^[0-9a-f]{40}$")


class BootstrapAdapterError(RuntimeError):
    """Sanitized, typed failure crossing the immutable Bootstrap adapter boundary."""

    def __init__(self, category: str, stage: str, summary: str, *, error_code: str = "", retryable: bool = False):
        super().__init__(summary)
        self.error_code = error_code
        self.category = category
        self.stage = stage
        self.summary = summary
        self.retryable = retryable


def _adapter_error(exc: Exception, stage: str) -> BootstrapAdapterError:
    """Classify Bootstrap exceptions without exposing raw CLI/API output or payloads."""
    name = type(exc).__name__
    stable_code = getattr(exc, "code", "")
    stable_source_errors = {
        "SOURCE_DEFAULT_BRANCH_REF_MISSING": "The Bootstrap default-branch tracking ref is missing from the exact source checkout.",
        "SOURCE_COMMIT_NOT_ANCESTOR": "The requested Bootstrap commit is not an ancestor of the verified default branch.",
        "SOURCE_CHECKOUT_INVALID": "The exact Bootstrap source checkout failed identity or integrity verification.",
    }
    if stable_code in stable_source_errors:
        return BootstrapAdapterError("SOURCE_VALIDATION_FAILED", stage, stable_source_errors[stable_code],
                                     error_code=stable_code)
    message = " ".join(str(exc).split()).lower()
    if any(token in message for token in ("permission", "not authorized", "forbidden", "http 401", "http 403", "401", "403")):
        return BootstrapAdapterError("ACCESS_DENIED", stage,
            "GitHub denied access to the target or a required resource. Verify the exact App installation and minimum permission grants.")
    if name == "GitHubAPIError" and "graphql" in message:
        return BootstrapAdapterError("GRAPHQL_ERROR", stage,
            "The Bootstrap adapter's GitHub GraphQL operation failed. Inspect the correlated workflow run and verify GraphQL access and target state.")
    if name == "GitHubAPIError":
        return BootstrapAdapterError("GITHUB_API_ERROR", stage,
            "The Bootstrap adapter's GitHub API operation failed. Verify the exact target, App grant, and resource state.")
    if isinstance(exc, ValueError):
        source_markers = ("source", "manifest", "schema", "bootstrap", "commit", "checkout", "profile")
        if any(token in message for token in source_markers):
            return BootstrapAdapterError("SOURCE_INCOMPATIBLE", stage,
                "The pinned Bootstrap source or its adoption contract is incompatible with this Gateway adapter. Align the pinned source contract before retrying.")
        return BootstrapAdapterError("VALIDATION_ERROR", stage,
            "Bootstrap rejected an adoption input or observed repository state. Correct the reported validation condition before retrying.")
    return BootstrapAdapterError("BOOTSTRAP_ADAPTER_ERROR", stage,
        "The Bootstrap adapter failed unexpectedly. Inspect the correlated workflow run; no raw exception or API response was published.")


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                            text=True, check=False, timeout=20)
    if result.returncode:
        raise BootstrapAdapterError("SOURCE_INCOMPATIBLE", "bootstrap_source_preflight", "Pinned Bootstrap source checkout could not be verified.")
    return result.stdout.strip()

def execute(request: GatewayRequest) -> dict[str, Any]:
    params = request.params
    source_commit = params["source_commit"]
    if source_commit != BOOTSTRAP_SOURCE_COMMIT:
        raise BootstrapAdapterError("SOURCE_INCOMPATIBLE", "bootstrap_source_preflight", "Request source revision does not match the Gateway-approved immutable Bootstrap revision.")
    root_value = os.environ.get("BOOTSTRAP_SOURCE_ROOT")
    if not root_value:
        raise BootstrapAdapterError("SOURCE_INCOMPATIBLE", "bootstrap_source_preflight", "Pinned Bootstrap source checkout is unavailable.")
    root = Path(root_value).resolve()
    if not root.is_dir() or not SHA_RE.fullmatch(source_commit):
        raise BootstrapAdapterError("SOURCE_INCOMPATIBLE", "bootstrap_source_preflight", "Pinned Bootstrap source identity is invalid.")
    if _git(root, "rev-parse", "HEAD") != source_commit:
        raise BootstrapAdapterError("SOURCE_INCOMPATIBLE", "bootstrap_source_preflight", "Bootstrap checkout does not match the requested immutable source commit.")
    remote = _git(root, "remote", "get-url", "origin").removesuffix(".git").lower()
    if remote not in {"https://github.com/mojtaba-arvin/github-repository-bootstrap",
                      "git@github.com:mojtaba-arvin/github-repository-bootstrap"}:
        raise BootstrapAdapterError("SOURCE_INCOMPATIBLE", "bootstrap_source_preflight", "Bootstrap source checkout is not the fixed canonical repository.")
    scripts = root / "scripts"
    adoption_scripts = scripts / "github-repository-bootstrap"
    if not (adoption_scripts / "adoption.py").is_file() or not (adoption_scripts / "adoption_contract.py").is_file():
        raise BootstrapAdapterError("SOURCE_INCOMPATIBLE", "bootstrap_source_preflight", "Pinned Bootstrap adoption entry point is missing.")
    sys.path.insert(0, str(scripts))
    sys.path.insert(0, str(adoption_scripts))
    try:
        import adoption
        import adoption_contract
    except Exception as exc:
        raise _adapter_error(exc, "bootstrap_import") from exc
    try:
        preview = adoption.inspect_adoption(request.repository, SOURCE_REPOSITORY, source_commit, root, "standard-agent")
    except Exception as exc:
        raise _adapter_error(exc, "bootstrap_preview") from exc
    if not isinstance(preview, dict):
        raise TaskError("Bootstrap Preview returned an invalid result")
    if preview.get("status") != "READY":
        return _result("bootstrap.adoption", "error", {
            "adoption_status": preview.get("status", "INVALID"), "preview": preview,
            "source_commit": source_commit, "writes_performed": False})
    try:
        gateway_repository = os.environ.get("GITHUB_REPOSITORY", "")
        gateway_commit = os.environ.get("GITHUB_SHA", "")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", gateway_repository) or not SHA_RE.fullmatch(gateway_commit):
            raise ValueError("Gateway source identity is unavailable")
        document = adoption_contract.canonical_plan_document(
            target_repository=request.repository, default_branch=preview["default_branch"],
            destination_base_sha=preview["destination_base_sha"], source_repository=SOURCE_REPOSITORY,
            source_commit=source_commit,
            gateway_source={"repository": gateway_repository, "commit": gateway_commit, "version": "gateway-protocol-v1"},
            profile="standard-agent", plan=preview)
        digest = adoption_contract.plan_digest(document)
    except (KeyError, TypeError, ValueError) as exc:
        raise TaskError("Bootstrap Preview could not be bound to the canonical plan digest") from exc
    if params["operation"] == "preview":
        return _result("bootstrap.adoption", "ok", {
            "adoption_status":"READY", "repository":request.repository,
            "source_repository":SOURCE_REPOSITORY, "source_commit":source_commit,
            "profile":"standard-agent", "default_branch":preview["default_branch"],
            "destination_base_sha":preview["destination_base_sha"], "plan_digest":digest,
            "plan":preview, "writes_performed":False})
    if preview.get("destination_base_sha") != params["destination_base_sha"]:
        return _result("bootstrap.adoption", "error", {
            "adoption_status":"STALE_DESTINATION",
            "expected_destination_base_sha":params["destination_base_sha"],
            "actual_destination_base_sha":preview.get("destination_base_sha"), "writes_performed":False})
    if digest != params["plan_digest"]:
        return _result("bootstrap.adoption", "error", {
            "adoption_status":"STALE_PLAN", "expected_plan_digest":params["plan_digest"],
            "actual_plan_digest":digest, "writes_performed":False})
    try:
        from adoption_apply import create_adoption_pr
        applied = create_adoption_pr(request.repository, SOURCE_REPOSITORY, source_commit, root, "standard-agent")
    except Exception as exc:
        failure = _adapter_error(exc, "bootstrap_apply")
        return _result("bootstrap.adoption", "partial", {
            "adoption_status":"PARTIAL", "repository":request.repository, "source_commit":source_commit,
            "destination_base_sha":params["destination_base_sha"], "plan_digest":digest,
            "idempotency_key":params["idempotency_key"], "reconciliation_required":True,
            "writes_may_have_occurred":True,
            "failure": {"category": failure.category, "stage": failure.stage,
                        "retryable": failure.retryable, "summary": failure.summary}})
    status = applied.get("status") if isinstance(applied, dict) else None
    if status not in {"PULL_REQUEST_CREATED","EXISTING_PR"}:
        return _result("bootstrap.adoption", "error", {
            "adoption_status":status or "INVALID", "apply_result":applied, "writes_may_have_occurred":False})
    return _result("bootstrap.adoption", "ok", {
        "adoption_status":status, "repository":request.repository, "source_commit":source_commit,
        "destination_base_sha":params["destination_base_sha"], "plan_digest":digest,
        "idempotency_key":params["idempotency_key"], "apply_result":applied, "read_back_verified":True})
