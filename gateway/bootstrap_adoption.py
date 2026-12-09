"""Gateway adapter for the canonical, immutable Bootstrap adoption engine."""
from __future__ import annotations
import json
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

def _git(root: Path, *args: str) -> str:
    try:
        result = subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                                text=True, check=False, timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        raise BootstrapAdapterError(
            "SOURCE_VALIDATION_FAILED", "bootstrap_source_preflight",
            "Pinned Bootstrap source checkout could not be verified.",
            error_code="SOURCE_CHECKOUT_INVALID",
        ) from exc
    if result.returncode:
        raise BootstrapAdapterError(
            "SOURCE_VALIDATION_FAILED", "bootstrap_source_preflight",
            "Pinned Bootstrap source checkout could not be verified.",
            error_code="SOURCE_CHECKOUT_INVALID",
        )
    return result.stdout.strip()


def _actor_commit_identity() -> dict[str, str] | None:
    """Resolve commit metadata only from the Gateway's trusted actor map."""
    actor_id = os.environ.get("GATEWAY_ACTOR_ID", "").strip()
    actor_login = os.environ.get("GATEWAY_ACTOR_LOGIN", "").strip()
    if not actor_id.isdigit() or not actor_login:
        return None
    config_path = Path(__file__).resolve().parents[1] / ".github" / "actor-commit-identities.json"
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    actors = config.get("actors") if isinstance(config, dict) else None
    entry = actors.get(actor_id) if isinstance(actors, dict) else None
    if not isinstance(entry, dict) or entry.get("login") != actor_login:
        return None
    name, email = entry.get("name"), entry.get("email")
    if not isinstance(name, str) or not name.strip() or not isinstance(email, str) or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        return None
    return {"name": name, "email": email}

class BootstrapAdapterError(RuntimeError):
    """Sanitized, typed failure crossing the immutable Bootstrap adapter boundary."""

    def __init__(self, category: str, stage: str, summary: str, *, error_code: str = "", retryable: bool = False):
        super().__init__(summary)
        self.category = category
        self.stage = stage
        self.summary = summary
        self.error_code = error_code
        self.retryable = retryable


def _adapter_error(exc: Exception, stage: str) -> BootstrapAdapterError:
    """Map Bootstrap failures to stable, allow-listed diagnostics."""
    code = getattr(exc, "code", "")
    stable_errors = {
        "SOURCE_DEFAULT_BRANCH_REF_MISSING": ("SOURCE_VALIDATION_FAILED", "The Bootstrap default-branch tracking ref is missing from the exact source checkout."),
        "SOURCE_COMMIT_NOT_ANCESTOR": ("SOURCE_VALIDATION_FAILED", "The requested Bootstrap commit is not an ancestor of the verified default branch."),
        "SOURCE_CHECKOUT_INVALID": ("SOURCE_VALIDATION_FAILED", "The exact Bootstrap source checkout failed identity or integrity verification."),
        "SOURCE_CONTRACT_MISSING": ("SOURCE_CONTRACT_FAILED", "A required pinned Bootstrap source contract file is missing."),
        "SOURCE_CONTRACT_INVALID": ("SOURCE_CONTRACT_FAILED", "The pinned Bootstrap source contract is invalid."),
        "PACKAGE_INTEGRITY_FAILED": ("PACKAGE_INTEGRITY_FAILED", "The pinned Bootstrap package contract or dependency closure failed integrity validation."),
        "DESTINATION_UNAVAILABLE": ("DESTINATION_UNAVAILABLE", "The destination repository metadata could not be read."),
        "DESTINATION_MANIFEST_INVALID": ("DESTINATION_MANIFEST_INVALID", "The destination Bootstrap manifest is invalid or unreadable."),
        "DESTINATION_PATH_COLLISION": ("DESTINATION_CONFLICT", "The destination contains a path collision or managed-file drift."),
    }
    if not code and str(exc) in stable_errors:
        code = str(exc)
    if code in stable_errors:
        category, summary = stable_errors[code]
        return BootstrapAdapterError(category, stage, summary, error_code=code)

    name = type(exc).__name__
    message = " ".join(str(exc).split()).lower()
    if name == "GitHubAPIError":
        if any(token in message for token in ("permission", "forbidden", "401", "403", "not authorized")):
            return BootstrapAdapterError("ACCESS_DENIED", stage,
                "GitHub denied access to the target or a required resource.")
        if "graphql" in message:
            return BootstrapAdapterError("GRAPHQL_ERROR", stage,
                "The Bootstrap GitHub GraphQL operation failed.")
        return BootstrapAdapterError("GITHUB_API_ERROR", stage,
            "The Bootstrap GitHub API operation failed.")
    # Only explicit, allow-listed Bootstrap codes are classified as expected
    # source/destination failures. A bare ValueError is not evidence of a
    # destination validation problem; preserve it as an internal failure.
    if isinstance(exc, OSError):
        return BootstrapAdapterError("DESTINATION_UNAVAILABLE", stage,
            "A required repository resource could not be read.")
    return BootstrapAdapterError("INTERNAL_ERROR", stage,
        "Bootstrap Preview failed unexpectedly. Inspect the correlated workflow run.")


def _compact_preview(preview: dict[str, Any]) -> dict[str, Any]:
    """Keep the public Preview reviewable without truncating its digest."""
    def verification_summary(key: str) -> dict[str, Any]:
        entries = preview.get(key, [])
        counts: dict[str, int] = {}
        if isinstance(entries, list):
            for entry in entries:
                status = entry.get("status", "UNKNOWN") if isinstance(entry, dict) else "UNKNOWN"
                counts[status] = counts.get(status, 0) + 1
        return {"count": sum(counts.values()), "status_counts": dict(sorted(counts.items()))}

    raw_operations = preview.get("operations", [])
    operation_paths = [
        item["path"]
        for item in raw_operations
        if isinstance(item, dict) and isinstance(item.get("path"), str)
    ] if isinstance(raw_operations, list) else []

    compact = {
        "status": preview.get("status"),
        "adoption_profile": preview.get("adoption_profile"),
        "default_branch": preview.get("default_branch"),
        "destination_base_sha": preview.get("destination_base_sha"),
        "manifest_schema_version": preview.get("manifest_schema_version"),
        "inspected_managed_paths": preview.get("inspected_managed_paths"),
        "inventory_scope": preview.get("inventory_scope"),
        "summary": preview.get("summary"),
        "conflicts": preview.get("conflicts", []),
        "agents_integration": preview.get("agents_integration"),
        "gateway_child_validation": preview.get("gateway_child_validation", {"status": "NOT_RUN"}),
        "source_verification_summary": verification_summary("source_verification"),
        "destination_verification_summary": verification_summary("destination_verification"),
        "operation_paths": operation_paths,
        "operation_count": len(operation_paths),
        "plan_id": preview.get("plan_id"),
        "adopt_identical": preview.get("adopt_identical", []),
        "preserved_destination_paths": preview.get("preserved_destination_paths", []),
        "next_action": preview.get("next_action"),
    }
    package_validation = preview.get("package_integrity_validation")
    if isinstance(package_validation, dict):
        compact["package_integrity_validation"] = {
            key: package_validation[key]
            for key in ("status", "error_codes", "summary")
            if key in package_validation
        }
    error_codes = preview.get("error_codes")
    if isinstance(error_codes, list) and error_codes:
        compact["error_codes"] = error_codes
    return compact


def execute(request: GatewayRequest) -> dict[str, Any]:
    params = request.params
    source_commit = params["source_commit"]
    if source_commit != BOOTSTRAP_SOURCE_COMMIT:
        raise TaskError("request does not match the Gateway-approved immutable Bootstrap revision")
    root_value = os.environ.get("BOOTSTRAP_SOURCE_ROOT")
    if not root_value:
        raise BootstrapAdapterError("SOURCE_VALIDATION_FAILED", "bootstrap_source_preflight", "Pinned Bootstrap source checkout is unavailable.", error_code="SOURCE_CHECKOUT_INVALID")
    root = Path(root_value).resolve()
    if not root.is_dir() or not SHA_RE.fullmatch(source_commit):
        raise BootstrapAdapterError("SOURCE_VALIDATION_FAILED", "bootstrap_source_preflight", "Pinned Bootstrap source identity is invalid.", error_code="SOURCE_CHECKOUT_INVALID")
    if _git(root, "rev-parse", "HEAD") != source_commit:
        raise BootstrapAdapterError("SOURCE_VALIDATION_FAILED", "bootstrap_source_preflight", "Bootstrap checkout does not match the requested immutable source commit.", error_code="SOURCE_CHECKOUT_INVALID")
    remote = _git(root, "remote", "get-url", "origin").removesuffix(".git").lower()
    if remote not in {"https://github.com/mojtaba-arvin/github-repository-bootstrap",
                      "git@github.com:mojtaba-arvin/github-repository-bootstrap"}:
        raise BootstrapAdapterError("SOURCE_VALIDATION_FAILED", "bootstrap_source_preflight", "Bootstrap source checkout is not the fixed canonical repository.", error_code="SOURCE_CHECKOUT_INVALID")
    scripts = root / "scripts"
    adoption_scripts = scripts / "github-repository-bootstrap"
    if not (adoption_scripts / "adoption.py").is_file() or not (adoption_scripts / "adoption_contract.py").is_file():
        raise BootstrapAdapterError("SOURCE_CONTRACT_FAILED", "bootstrap_source_preflight", "Pinned Bootstrap adoption entry point is missing.", error_code="SOURCE_CONTRACT_MISSING")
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
        failure = _adapter_error(exc, "bootstrap_preview")
        return _result("bootstrap.adoption", "error", {
            "adoption_status": "PREVIEW_FAILED",
            "error_category": failure.category,
            "error_code": failure.error_code,
            "stage": failure.stage,
            "retryable": failure.retryable,
            "summary": failure.summary,
            "source_commit": source_commit,
            "writes_performed": False,
        })
    if not isinstance(preview, dict):
        raise TaskError("Bootstrap Preview returned an invalid result")
    if preview.get("status") == "ALREADY_ADOPTED":
        # Bootstrap has authoritatively determined that adoption is already
        # complete. Treat this as a successful read-only no-op, not an
        # unexpected adapter failure; there is no digest or Apply to perform.
        return _result("bootstrap.adoption", "ok", {
            "adoption_status": "ALREADY_ADOPTED",
            "repository": request.repository,
            "source_repository": SOURCE_REPOSITORY,
            "source_commit": source_commit,
            "profile": "standard-agent",
            "default_branch": preview.get("default_branch"),
            "destination_base_sha": preview.get("destination_base_sha"),
            "plan": _compact_preview(preview),
            "next_action": preview.get("next_action"),
            "apply_required": False,
            "writes_performed": False,
        })
    if preview.get("status") != "READY":
        error_codes = preview.get("error_codes", [])
        error_code = preview.get("error_code") or (error_codes[0] if isinstance(error_codes, list) and error_codes else "")
        if not error_code and preview.get("status") == "BLOCKED_INVALID_MANIFEST":
            error_code = "DESTINATION_MANIFEST_INVALID"
        if not error_code and preview.get("status") == "BLOCKED":
            error_code = "DESTINATION_PATH_COLLISION"
        failure = _adapter_error(ValueError(error_code or "adoption preview blocked"), "bootstrap_preview")
        return _result("bootstrap.adoption", "error", {
            "adoption_status": preview.get("status", "INVALID"),
            "error_category": failure.category,
            "error_code": failure.error_code,
            "stage": failure.stage,
            "retryable": failure.retryable,
            "summary": failure.summary,
            "preview": _compact_preview(preview),
            "source_commit": source_commit,
            "writes_performed": False})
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
            "plan_id":preview.get("plan_id"), "plan":_compact_preview(preview), "writes_performed":False})
    if preview.get("destination_base_sha") != params["destination_base_sha"]:
        return _result("bootstrap.adoption", "error", {
            "adoption_status":"STALE_DESTINATION",
            "expected_destination_base_sha":params["destination_base_sha"],
            "actual_destination_base_sha":preview.get("destination_base_sha"), "writes_performed":False})
    if digest != params["plan_digest"]:
        return _result("bootstrap.adoption", "error", {
            "adoption_status":"STALE_PLAN", "expected_plan_digest":params["plan_digest"],
            "actual_plan_digest":digest, "writes_performed":False})
    commit_identity = _actor_commit_identity()
    if commit_identity is None:
        return _result("bootstrap.adoption", "error", {
            "adoption_status": "COMMIT_IDENTITY_UNAVAILABLE",
            "error_category": "ACTOR_NOT_CONFIGURED",
            "error_code": "COMMIT_IDENTITY_UNAVAILABLE",
            "stage": "bootstrap_apply_preflight",
            "summary": "The authenticated Gateway actor has no trusted commit identity mapping.",
            "repository": request.repository,
            "source_commit": source_commit,
            "writes_performed": False,
        })
    try:
        from adoption_apply import create_adoption_pr
        applied = create_adoption_pr(
            request.repository, SOURCE_REPOSITORY, source_commit, root, "standard-agent",
            expected_plan_id=preview.get("plan_id"),
            commit_identity=commit_identity,
        )
    except Exception as exc:
        source_module = sys.modules.get("template_update")
        source_checkout_error = getattr(source_module, "SourceCheckoutError", None)
        if isinstance(source_checkout_error, type) and isinstance(exc, source_checkout_error):
            failure = _adapter_error(exc, "bootstrap_apply_source_verification")
            return _result("bootstrap.adoption", "error", {
                "adoption_status": "BLOCKED_SOURCE_VALIDATION",
                "error_category": failure.category,
                "error_code": failure.error_code,
                "stage": failure.stage,
                "retryable": failure.retryable,
                "summary": failure.summary,
                "repository": request.repository,
                "source_commit": source_commit,
                "writes_performed": False,
            })
        failure = _adapter_error(exc, "bootstrap_apply")
        return _result("bootstrap.adoption", "partial", {
            "adoption_status": "PARTIAL",
            "error_category": failure.category,
            "error_code": failure.error_code,
            "stage": failure.stage,
            "retryable": failure.retryable,
            "summary": failure.summary,
            "repository": request.repository,
            "source_commit": source_commit,
            "destination_base_sha": params["destination_base_sha"],
            "plan_digest": digest,
            "idempotency_key": params["idempotency_key"],
            "reconciliation_required": True,
            "writes_may_have_occurred": True,
        })
    status = applied.get("status") if isinstance(applied, dict) else None
    if status == "PARTIAL":
        reason = applied.get("reason") if isinstance(applied, dict) else None
        safe_reason = reason if reason in {"POST_WRITE_HASH_VALIDATION_ERROR"} else "POST_WRITE_VERIFICATION_FAILED"
        return _result("bootstrap.adoption", "partial", {
            "adoption_status": "PARTIAL",
            "error_category": "POST_WRITE_VERIFICATION_FAILED",
            "error_code": safe_reason,
            "stage": "apply_readback",
            "repository": request.repository,
            "source_commit": source_commit,
            "destination_base_sha": params["destination_base_sha"],
            "plan_digest": digest,
            "idempotency_key": params["idempotency_key"],
            "pull_request_number": applied.get("pull_request_number"),
            "pull_request_url": applied.get("pull_request_url"),
            "head_sha": applied.get("head_sha"),
            "reconciliation_required": True,
            "writes_may_have_occurred": True,
        })
    if status in {"STALE_PREVIEW", "STALE_DESTINATION", "BLOCKED", "BLOCKED_PREVIEW_ID_REQUIRED"}:
        return _result("bootstrap.adoption", "error", {
            "adoption_status": status,
            "error_category": "APPLY_PREFLIGHT_FAILED",
            "error_code": status,
            "stage": "bootstrap_apply_preflight",
            "summary": "The destination changed or the deterministic adoption preflight is blocked.",
            "repository": request.repository,
            "source_commit": source_commit,
            "destination_base_sha": params["destination_base_sha"],
            "plan_digest": digest,
            "writes_performed": False,
        })
    if status not in {"PULL_REQUEST_CREATED", "EXISTING_PR"}:
        return _result("bootstrap.adoption", "partial", {
            "adoption_status": "PARTIAL",
            "error_category": "INTERNAL_ERROR",
            "error_code": "APPLY_RESULT_UNCLASSIFIED",
            "stage": "bootstrap_apply_result",
            "summary": "Bootstrap Apply returned an unrecognized result; reconcile the destination before retrying.",
            "repository": request.repository,
            "source_commit": source_commit,
            "destination_base_sha": params["destination_base_sha"],
            "plan_digest": digest,
            "idempotency_key": params["idempotency_key"],
            "reconciliation_required": True,
            "writes_may_have_occurred": True,
        })
    return _result("bootstrap.adoption", "ok", {
        "adoption_status":status, "repository":request.repository, "source_commit":source_commit,
        "destination_base_sha":params["destination_base_sha"], "plan_digest":digest,
        "idempotency_key":params["idempotency_key"], "apply_result":applied, "read_back_verified":True})
