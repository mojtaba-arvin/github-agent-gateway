"""Gateway adapter for the canonical, immutable Bootstrap adoption engine."""
from __future__ import annotations
import base64
import hashlib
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
        "gateway_child_validation": preview.get("gateway_child_validation", {"status": "BLOCKED", "mode": "BOOTSTRAP_CHILD"}),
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


def _bootstrap_child_owners(source_root: Path) -> dict[str, str]:
    """Resolve Gateway child ownership from the verified, pinned Bootstrap manifest."""
    try:
        manifest = json.loads((source_root / "bootstrap-manifest.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("pinned Bootstrap manifest is unavailable or invalid for Gateway child ownership") from exc
    if (not isinstance(manifest, dict)
            or manifest.get("schema_version") != 2
            or manifest.get("repository") != SOURCE_REPOSITORY):
        raise ValueError("pinned Bootstrap manifest identity is invalid for Gateway child ownership")
    desired = manifest.get("desired_state")
    managed = desired.get("managed_paths") if isinstance(desired, dict) else None
    if not isinstance(managed, dict):
        raise ValueError("pinned Bootstrap manifest has no managed-path ownership map")
    expected_paths = (
        ".github/agent-gateway.json",
        ".github/agent-gateway-skill.json",
        ".github/agent-capabilities.md",
    )
    owners: dict[str, str] = {}
    for path in expected_paths:
        entry = managed.get(path)
        owner = entry.get("owner") if isinstance(entry, dict) else None
        if owner != "externally-managed":
            raise ValueError("pinned Bootstrap manifest does not declare Gateway child ownership as externally-managed")
        owners[path] = owner
    return owners


def _gateway_child_files(
    gateway_source: dict[str, Any],
    gateway_token: str | None,
    bootstrap_source_root: Path,
) -> list[dict[str, Any]]:
    """Read exactly the manifest-declared Gateway child files and Bootstrap-owned ownership map."""
    from .instance import _api_get, _read_text_file, _repo_path

    owners = _bootstrap_child_owners(bootstrap_source_root)
    repository = gateway_source["repository"]
    source_commit = gateway_source["commit"]
    repository_path = _repo_path(repository)
    manifest_text = _read_text_file(
        repository_path, "templates/target-installation-manifest.json", source_commit, gateway_token
    )
    manifest = json.loads(manifest_text)
    expected = {
        ".github/agent-gateway.json": ("templates/target-agent-gateway.json", "central_gateway_locator"),
        ".github/agent-gateway-skill.json": ("templates/target-agent-skill.json", "generated_skill_lock"),
        ".github/agent-capabilities.md": ("templates/agent-capabilities.md", "capability_documentation"),
    }
    declared = manifest.get("bootstrap_child_files") if isinstance(manifest, dict) else None
    if (not isinstance(manifest, dict) or manifest.get("schema_version") != 1
            or manifest.get("document_type") != "gateway_target_installation_bundle"
            or manifest.get("owner") != "github-agent-gateway"
            or not isinstance(declared, list) or len(declared) != len(expected)):
        raise ValueError("pinned Gateway installation manifest has an invalid or incomplete Bootstrap child file set")
    declared_by_destination: dict[str, dict[str, Any]] = {}
    for item in declared:
        if not isinstance(item, dict):
            raise ValueError("pinned Gateway installation manifest contains an invalid child entry")
        destination = item.get("destination")
        if not isinstance(destination, str) or destination in declared_by_destination:
            raise ValueError("pinned Gateway installation manifest contains a duplicate child destination")
        declared_by_destination[destination] = item
    if set(declared_by_destination) != set(expected):
        raise ValueError("pinned Gateway installation manifest child destinations differ from the Bootstrap contract")
    invariants = manifest.get("bootstrap_child_invariants")
    expected_invariants = {
        "parent_owned_destinations": [
            ".github/agent-policy.json",
            ".github/workflows/agent-task.yml",
            ".github/agent-tasks/inspect.sh",
            ".github/agent-tasks/test.sh",
            ".github/agent-tasks/build.sh",
        ],
        "creates_issue": False,
        "creates_branch": False,
        "creates_commit": False,
        "creates_pull_request": False,
        "starts_workflow": False,
        "merges": False,
    }
    if invariants != expected_invariants:
        raise ValueError("pinned Gateway installation manifest has unexpected child execution ownership")

    commit, _ = _api_get(repository_path + "/commits/" + source_commit, gateway_token)
    tree_sha = ((commit.get("commit") or {}).get("tree") or {}).get("sha") if isinstance(commit, dict) else None
    if not isinstance(tree_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", tree_sha):
        raise ValueError("pinned Gateway commit has no verified source tree")
    tree, _ = _api_get(repository_path + "/git/trees/" + tree_sha + "?recursive=1", gateway_token)
    entries = tree.get("tree") if isinstance(tree, dict) else None
    if not isinstance(tree, dict) or tree.get("truncated") is True or not isinstance(entries, list):
        raise ValueError("pinned Gateway source tree is incomplete")
    tree_by_path = {
        item.get("path"): item for item in entries
        if isinstance(item, dict) and isinstance(item.get("path"), str)
    }

    result: list[dict[str, Any]] = []
    for destination, (expected_source, expected_kind) in expected.items():
        declaration = declared_by_destination[destination]
        source_path = declaration.get("source")
        if source_path != expected_source or declaration.get("kind") != expected_kind:
            raise ValueError("pinned Gateway child source mapping differs from the Bootstrap contract")
        if destination == ".github/agent-gateway-skill.json":
            if declaration.get("generated_fields") != ["source.ref", "version"]:
                raise ValueError("pinned Gateway Skill lock generated-field contract is invalid")
        elif "generated_fields" in declaration:
            raise ValueError("pinned Gateway child manifest declares unsupported generated fields")
        tree_entry = tree_by_path.get(source_path)
        if (not isinstance(tree_entry, dict) or tree_entry.get("type") != "blob"
                or tree_entry.get("mode") not in {"100644", "100755"}):
            raise ValueError("pinned Gateway child source is missing or is not a regular file")
        content = _read_text_file(repository_path, source_path, source_commit, gateway_token)

        if destination == ".github/agent-gateway.json":
            document = json.loads(content)
            allowed = {
                "gateway_repository": repository,
                "gateway_ref": source_commit,
                "gateway_repository_id": gateway_source["repository_id"],
                "gateway_app_id": gateway_source["app_id"],
                "gateway_visibility": gateway_source["visibility"],
                "gateway_skill_version": gateway_source["version"],
            }
            if (not isinstance(document, dict) or document.get("schema_version") != 1
                    or set(document) != {"schema_version", *allowed.keys()}
                    or document.get("gateway_repository") is not None
                    or document.get("gateway_ref") != "REPLACE_WITH_REVIEWED_40_CHARACTER_GATEWAY_COMMIT_SHA"
                    or any(document.get(key) is not None for key in ("gateway_repository_id", "gateway_app_id", "gateway_visibility", "gateway_skill_version"))):
                raise ValueError("pinned Gateway locator template does not match its generated-field contract")
            document.update(allowed)
            content = json.dumps(document, indent=2, ensure_ascii=False) + "\n"
        elif destination == ".github/agent-gateway-skill.json":
            document = json.loads(content)
            source = document.get("source") if isinstance(document, dict) else None
            if (not isinstance(source, dict) or document.get("schema_version") != 1
                    or document.get("document_type") != "gateway_agent_skill_lock"
                    or document.get("skill") != "github-agent-gateway"
                    or source.get("repository_config") != ".github/agent-gateway.json"
                    or source.get("repository_field") != "gateway_repository"
                    or source.get("ref_field") != "gateway_ref"
                    or source.get("path") != "skills/github-agent-gateway/SKILL.md"
                    or source.get("version_file") != "VERSION"
                    or source.get("ref") != "REPLACE_WITH_REVIEWED_40_CHARACTER_GATEWAY_COMMIT_SHA"
                    or document.get("version") != gateway_source["version"]):
                raise ValueError("pinned Gateway Skill lock template does not match its generated-field contract")
            source["ref"] = source_commit
            document["version"] = gateway_source["version"]
            content = json.dumps(document, indent=2, ensure_ascii=False) + "\n"

        encoded = content.encode("utf-8")
        result.append({
            "path": destination,
            "source_path": source_path,
            "owner": owners[destination],
            "mode": tree_entry["mode"],
            "content": encoded,
            "sha256": hashlib.sha256(encoded).hexdigest(),
        })
    return result


def _target_snapshot_matches(
    snapshot: dict[str, Any] | None,
    qualified_target: dict[str, Any] | None,
    repository: str,
    target_repository_id: int,
) -> bool:
    """Bind the GraphQL snapshot to the GH-022 numeric REST repository identity."""
    return (
        isinstance(snapshot, dict)
        and isinstance(qualified_target, dict)
        and isinstance(snapshot.get("nameWithOwner"), str)
        and snapshot["nameWithOwner"].casefold() == repository.casefold()
        and isinstance(qualified_target.get("repository"), str)
        and qualified_target["repository"].casefold() == repository.casefold()
        and type(qualified_target.get("repository_id")) is int
        and qualified_target["repository_id"] == target_repository_id
    )


def _build_child_result(
    request: GatewayRequest,
    source_root: Path,
    gateway_token: str | None,
    target_app_token: str,
    target_app_id: int,
    target_installation_id: int,
    target_repository_id: int,
) -> dict[str, Any]:
    """Qualify the pinned Gateway/App and adapt its validated child plan to Bootstrap's input."""
    from .instance import (
        build_bootstrap_adoption_child_result,
        build_bootstrap_child_result,
        discover_gateway_instance,
    )

    import adoption
    gateway_source, _ = adoption.load_gateway_source_contract(
        source_root, request.params["source_commit"]
    )
    config = {
        "schema_version": 1,
        "gateway_repository": gateway_source["repository"],
        "gateway_repository_id": gateway_source["repository_id"],
        "gateway_app_id": gateway_source["app_id"],
        "gateway_ref": gateway_source["commit"],
        "gateway_visibility": gateway_source["visibility"],
        "gateway_skill_version": gateway_source["version"],
    }
    required_permissions = {"contents": "read"}
    qualification = discover_gateway_instance(
        config,
        request.repository,
        gateway_token=gateway_token,
        target_app_token=target_app_token,
        required_permissions=required_permissions,
        target_app_id=target_app_id,
        target_installation_id=target_installation_id,
        expected_target_repository_id=target_repository_id,
    )
    if qualification.get("qualified") is not True:
        raise BootstrapAdapterError(
            "GATEWAY_QUALIFICATION_FAILED",
            "gateway_child_qualification",
            "The pinned Gateway or its App installation could not be qualified for this exact target.",
            error_code=str(qualification.get("status", "GATEWAY_QUALIFICATION_FAILED")),
        )

    from template_update import repository_snapshot
    snapshot = repository_snapshot(request.repository)
    default_ref = snapshot.get("defaultBranchRef") if isinstance(snapshot, dict) else None
    target_sha = ((default_ref or {}).get("target") or {}).get("oid") if isinstance(default_ref, dict) else None
    target_branch = default_ref.get("name") if isinstance(default_ref, dict) else None
    target = qualification.get("target")
    if (not _target_snapshot_matches(snapshot, target, request.repository, target_repository_id)
            or not isinstance(target_branch, str) or not target_branch
            or not isinstance(target_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", target_sha)):
        raise BootstrapAdapterError(
            "GATEWAY_TARGET_MISMATCH",
            "gateway_child_target",
            "The destination identity, default branch, or exact base SHA could not be verified.",
            error_code="GATEWAY_TARGET_MISMATCH",
        )
    target_context = {
        "repository": request.repository,
        "default_branch": target_branch,
        "destination_base_sha": target_sha,
        "repository_id": target_repository_id,
        "visibility": target["visibility"],
    }
    source_files = _gateway_child_files(gateway_source, gateway_token, source_root)
    child_files = [
        {
            "path": item["path"],
            "mode": item["mode"],
            "content": item["content"].decode("utf-8"),
            "sha256": item["sha256"],
        }
        for item in source_files
    ]
    child_plan = build_bootstrap_child_result(qualification, child_files)
    if child_plan.get("status") != "PREVIEW_PLAN_READY":
        error = child_plan.get("error") if isinstance(child_plan.get("error"), dict) else {}
        raise BootstrapAdapterError(
            "GATEWAY_CHILD_PLAN_FAILED",
            str(error.get("stage", "gateway_child_files")),
            "The pinned Gateway BOOTSTRAP_CHILD v1 plan failed validation.",
            error_code=str(error.get("code", "BOOTSTRAP_CHILD_FILES_INVALID")),
        )
    return build_bootstrap_adoption_child_result(
        qualification,
        child_plan,
        source_files,
        gateway_source=gateway_source,
        target=target_context,
        required_permissions=required_permissions,
    )


def _preview_target_context(
    preview: dict[str, Any],
    child_result: dict[str, Any],
    repository: str,
) -> tuple[str, str]:
    """Bind the final Preview response to the target context verified by BOOTSTRAP_CHILD."""
    target = child_result.get("target") if isinstance(child_result, dict) else None
    if not isinstance(target, dict) or target.get("repository") != repository:
        raise TaskError("Gateway child result does not bind the exact Preview target repository")
    default_branch = target.get("default_branch")
    destination_base_sha = target.get("destination_base_sha")
    if (not isinstance(default_branch, str) or not default_branch
            or not isinstance(destination_base_sha, str)
            or not SHA_RE.fullmatch(destination_base_sha)):
        raise TaskError("Gateway child result is missing its exact target branch or destination base SHA")
    for field, verified in (
        ("default_branch", default_branch),
        ("destination_base_sha", destination_base_sha),
    ):
        reported = preview.get(field)
        if reported is not None and reported != verified:
            raise TaskError("Bootstrap composite Preview target context differs from the verified Gateway child")
    return default_branch, destination_base_sha


def _normalize_apply_preview(preview: dict[str, Any], verified_destination_base_sha: str) -> dict[str, Any]:
    """Bind Apply's internal re-preview to the destination SHA verified by the child."""
    if not isinstance(preview, dict) or preview.get("status") != "READY":
        return preview
    if not SHA_RE.fullmatch(verified_destination_base_sha):
        raise TaskError("verified child destination SHA is invalid")
    observed = preview.get("destination_base_sha")
    if observed is None:
        return {**preview, "destination_base_sha": verified_destination_base_sha}
    if observed != verified_destination_base_sha:
        return {
            **preview,
            "status": "STALE_DESTINATION",
            "message": "Destination default branch changed after the verified Preview; rerun Preview before Apply.",
        }
    return preview


def execute(
    request: GatewayRequest,
    *,
    target_app_token: str,
    gateway_token: str | None,
    target_app_id: int,
    target_installation_id: int,
    target_repository_id: int,
) -> dict[str, Any]:
    params = request.params
    source_commit = params["source_commit"]
    if source_commit != BOOTSTRAP_SOURCE_COMMIT:
        raise TaskError("request does not match the Gateway-approved immutable Bootstrap revision")
    if not isinstance(target_app_token, str) or not target_app_token:
        raise TaskError("the target-scoped Gateway App installation token is unavailable")
    if os.environ.get("GH_APP_TOKEN") != target_app_token or os.environ.get("GH_TOKEN") != target_app_token:
        raise TaskError("Bootstrap GitHub CLI authentication must use the exact target-scoped App Installation Token")
    if (type(target_app_id) is not int or target_app_id <= 0
            or type(target_installation_id) is not int or target_installation_id <= 0
            or type(target_repository_id) is not int or target_repository_id <= 0):
        raise TaskError("the protected App token-mint identity or exact target repository ID is unavailable")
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
    except Exception as exc:
        raise _adapter_error(exc, "bootstrap_import") from exc

    try:
        child_result = _build_child_result(
            request, root, gateway_token, target_app_token, target_app_id,
            target_installation_id, target_repository_id,
        )
        preview = adoption.inspect_adoption(
            request.repository, SOURCE_REPOSITORY, source_commit, root, "standard-agent",
            gateway_child_result=child_result,
        )
    except BootstrapAdapterError as exc:
        return _result("bootstrap.adoption", "error", {
            "adoption_status": "GATEWAY_CHILD_QUALIFICATION_FAILED",
            "error_category": exc.category,
            "error_code": exc.error_code,
            "stage": exc.stage,
            "retryable": exc.retryable,
            "summary": exc.summary,
            "source_commit": source_commit,
            "writes_performed": False,
        })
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
        return _result("bootstrap.adoption", "ok", {
            "adoption_status": "ALREADY_ADOPTED",
            "repository": request.repository,
            "source_repository": SOURCE_REPOSITORY,
            "source_commit": source_commit,
            "gateway_child_validation": preview.get("gateway_child_validation"),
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
            "writes_performed": False,
        })

    if not isinstance(preview.get("gateway_child_validation"), dict) or preview["gateway_child_validation"].get("status") != "READY":
        raise TaskError("Bootstrap Preview did not return a verified Gateway child execution result")
    default_branch, destination_base_sha = _preview_target_context(
        preview, child_result, request.repository
    )
    digest = preview.get("composite_plan_digest")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise TaskError("Bootstrap Preview did not return its canonical composite plan digest")
    if params["operation"] == "preview":
        return _result("bootstrap.adoption", "ok", {
            "adoption_status": "READY",
            "repository": request.repository,
            "source_repository": SOURCE_REPOSITORY,
            "source_commit": source_commit,
            "gateway_child_validation": preview.get("gateway_child_validation"),
            "default_branch": default_branch,
            "destination_base_sha": destination_base_sha,
            "plan_digest": digest,
            "composite_plan_digest": digest,
            "plan_id": preview.get("plan_id"),
            "plan": _compact_preview(preview),
            "writes_performed": False,
        })
    if destination_base_sha != params["destination_base_sha"]:
        return _result("bootstrap.adoption", "error", {
            "adoption_status": "STALE_DESTINATION",
            "expected_destination_base_sha": params["destination_base_sha"],
            "actual_destination_base_sha": destination_base_sha,
            "writes_performed": False,
        })
    if digest != params["plan_digest"]:
        return _result("bootstrap.adoption", "error", {
            "adoption_status": "STALE_PLAN",
            "expected_plan_digest": params["plan_digest"],
            "actual_plan_digest": digest,
            "writes_performed": False,
        })
    if preview.get("gateway_child_validation", {}).get("status") != "READY":
        raise TaskError("Bootstrap Preview did not verify the Gateway child before Apply")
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
    original_inspect = adoption.inspect_adoption

    def inspect_for_apply(*args, **kwargs):
        recomputed = original_inspect(*args, **kwargs)
        return _normalize_apply_preview(recomputed, destination_base_sha)

    try:
        # Bootstrap's composite plan may keep the destination SHA only in the
        # verified Gateway child target. Bind that SHA to its internal Apply
        # re-preview so create_adoption_pr can still enforce exact-base checks.
        adoption.inspect_adoption = inspect_for_apply
        from adoption_apply import create_adoption_pr
        applied = create_adoption_pr(
            request.repository, SOURCE_REPOSITORY, source_commit, root, "standard-agent",
            expected_plan_id=preview.get("plan_id"),
            gateway_child_result=child_result,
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
    finally:
        adoption.inspect_adoption = original_inspect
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
            "summary": (" ".join(applied.get("message", "").split())[:240]
                        if isinstance(applied.get("message"), str) and applied.get("message").strip()
                        else "The destination changed or the deterministic adoption preflight is blocked."),
            "expected_destination_base_sha": applied.get("expected_base_sha"),
            "actual_destination_base_sha": applied.get("actual_base_sha"),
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
        "adoption_status": status,
        "repository": request.repository,
        "source_commit": source_commit,
        "destination_base_sha": params["destination_base_sha"],
        "plan_digest": digest,
        "composite_plan_digest": digest,
        "idempotency_key": params["idempotency_key"],
        "gateway_child_validation": preview.get("gateway_child_validation"),
        "apply_result": applied,
        "read_back_verified": True,
    })
