"""Gateway adapter for the canonical, immutable Bootstrap adoption engine."""
from __future__ import annotations
import base64
import hashlib
import json
from contextlib import nullcontext
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any
from .api_contract import BOOTSTRAP_SOURCE_COMMIT, BOOTSTRAP_SOURCE_REPOSITORY, GatewayRequest, TaskError
from .api_executor import _result
from .bootstrap_github_api_client import GatewayAppGitHubApiClient

BOOTSTRAP_CHILD_REQUIRED_PERMISSIONS = {"contents": "read"}

SOURCE_REPOSITORY = BOOTSTRAP_SOURCE_REPOSITORY
SHA_RE = re.compile(r"^[0-9a-f]{40}$")

def _bootstrap_client_context(adoption_scripts: Path, target_app_token: str, repository: str, gateway_read_token: str | None):
    """Use the pinned source's client injection contract when available."""
    if (adoption_scripts / "github_api_client.py").is_file():
        from github_api_client import use_github_api_client
        if not gateway_read_token:
            raise BootstrapAdapterError("SOURCE_READ_UNAVAILABLE", "bootstrap_source_preflight", "Gateway public-source read token is unavailable.")
        return use_github_api_client(GatewayAppGitHubApiClient(
            target_app_token, repository, source_token=gateway_read_token
        ))
    # Immutable legacy Bootstrap revisions use gh CLI directly. In the
    # protected workflow GH_TOKEN is the exact-target App token only.
    return nullcontext()


def _child_cli_diagnostic(child_plan: dict[str, Any]) -> str | None:
    """Return a bounded, credential-redacted validation message from the pinned child CLI."""
    error = child_plan.get("error") if isinstance(child_plan, dict) else None
    message = error.get("message") if isinstance(error, dict) else None
    if not isinstance(message, str) or not message.strip():
        return None
    detail = " ".join(message.split())
    # The generic redactor treats the substring "secret" as credential-bearing;
    # normalize the harmless phrase "non-secret" only for the redaction check.
    redaction_probe = re.sub(r"\bnon-secret\b", "noncredential", detail, flags=re.IGNORECASE)
    safe = _safe_exception_detail(ValueError(redaction_probe))
    if safe is None or safe == "[redacted credential-bearing exception detail]":
        return safe
    return detail[:240]


def _safe_exception_detail(exc: Exception) -> str | None:
    """Expose short diagnostics without leaking credentials or key material."""
    detail = " ".join(str(exc).split())
    if not detail:
        return None
    detail = re.sub(
        r"(?i)(?:/private/runner|/home/runner|/Users/[^/\\s]+|/tmp/[^/\\s]+)(?:/[^\\s]*)?",
        "[redacted path]",
        detail,
    )
    credential_pattern = re.compile(
        r"(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
        r"bearer\\s+\\S+|-----BEGIN [A-Z ]*PRIVATE KEY-----)",
        re.IGNORECASE,
    )
    if credential_pattern.search(detail) or any(
        term in detail.lower()
        for term in ("token", "private key", "authorization", "secret")
    ):
        return "[redacted credential-bearing exception detail]"
    return detail[:240]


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
    return {"name": name, "email": email, "login": actor_login}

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
    detail = _safe_exception_detail(exc)
    diagnostic = f"{name}: {detail}" if detail else name
    return BootstrapAdapterError(
        "INTERNAL_ERROR",
        stage,
        f"Bootstrap Preview failed unexpectedly ({diagnostic}). Inspect the correlated workflow run.",
        error_code="BOOTSTRAP_UNEXPECTED_EXCEPTION",
    )


def _compact_preview(preview: dict[str, Any]) -> dict[str, Any]:
    """Expose the canonical Bootstrap audit without duplicating bulky file arrays."""
    raw_operations = preview.get("operations", [])
    operation_count = len(raw_operations) if isinstance(raw_operations, list) else 0
    source_entries = preview.get("source_verification")
    if not isinstance(source_entries, list):
        source_entries = []
    destination_entries = preview.get("destination_verification")
    if not isinstance(destination_entries, list):
        destination_entries = []

    file_ownership: dict[str, dict[str, str]] = {}
    for owner_key, entries in (("source_owner", source_entries), ("destination_owner", destination_entries)):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            path = entry.get("path")
            owner = entry.get("owner")
            if isinstance(path, str) and isinstance(owner, str):
                file_ownership.setdefault(path, {})[owner_key] = owner
    ownership = preview.get("ownership")
    preserved_owners = ownership.get("preserved_destination_owners", {}) if isinstance(ownership, dict) else {}
    if isinstance(preserved_owners, dict):
        for path, owner in preserved_owners.items():
            if isinstance(path, str) and isinstance(owner, str):
                file_ownership.setdefault(path, {})["destination_owner"] = owner

    report = preview.get("preview_report")
    if not isinstance(report, dict):
        report = {}
    raw_decisions = report.get("file_changes", [])
    file_decisions = [
        {key: item[key] for key in (
            "path", "status", "decision", "source_sha256", "destination_sha256",
            "before_sha256", "after_sha256", "source_mode", "before_mode",
            "after_mode", "reason",
        ) if key in item}
        for item in raw_decisions if isinstance(item, dict)
    ] if isinstance(raw_decisions, list) else []

    compact = {
        "status": preview.get("status"),
        "plan_mode": preview.get("plan_mode"),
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
        "hash_verification": report.get("hash_verification"),
        "verification_counts": report.get("counts"),
        "file_decisions": file_decisions,
        "file_ownership": file_ownership,
        "operation_count": operation_count,
        "ownership": ownership if isinstance(ownership, dict) else {},
        "manifest_update": preview.get("manifest_update"),
        "manifest_sha256": preview.get("manifest_sha256"),
        "changed_paths": preview.get("changed_paths", []),
        "existing_pr": preview.get("existing_pr"),
        "plan_id": preview.get("plan_id"),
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


def _validate_bootstrap_child_cli_result(
    child_plan: dict[str, Any],
    qualification: dict[str, Any],
    source_files: list[dict[str, Any]],
) -> None:
    """Independently validate the unmodified CLI result against live Parent evidence."""
    from .instance import _canonical_sha256, verify_qualification_attestation

    expected_paths = {
        ".github/agent-gateway.json": "templates/target-agent-gateway.json",
        ".github/agent-gateway-skill.json": "templates/target-agent-skill.json",
        ".github/agent-capabilities.md": "templates/agent-capabilities.md",
    }
    expected_top_level = {
        "contract", "status", "qualified", "gateway", "source", "target",
        "installation", "attestation", "files", "files_digest", "execution",
    }
    if not isinstance(child_plan, dict) or set(child_plan) != expected_top_level:
        raise BootstrapAdapterError(
            "GATEWAY_CHILD_PLAN_INVALID", "gateway_child_output",
            "The pinned Gateway CLI returned an incomplete or unknown BOOTSTRAP_CHILD v1 result.",
            error_code="BOOTSTRAP_CHILD_SCHEMA_INVALID",
        )
    if (child_plan.get("contract") != {"name": "BOOTSTRAP_CHILD", "version": 1}
            or child_plan.get("status") != "PREVIEW_PLAN_READY"
            or child_plan.get("qualified") is not True):
        error = child_plan.get("error") if isinstance(child_plan.get("error"), dict) else {}
        code = error.get("code") if isinstance(error.get("code"), str) else child_plan.get("status")
        stage = error.get("stage") if isinstance(error.get("stage"), str) else "gateway_child_output"
        raise BootstrapAdapterError(
            "GATEWAY_CHILD_PLAN_FAILED", stage,
            "The pinned Gateway CLI did not produce a qualified BOOTSTRAP_CHILD plan.",
            error_code=code if isinstance(code, str) else "BOOTSTRAP_CHILD_QUALIFICATION_FAILED",
        )

    attestation = qualification.get("attestation")
    if (not verify_qualification_attestation(attestation)
            or child_plan.get("attestation") != attestation
            or any(child_plan.get(key) != qualification.get(key)
                   for key in ("gateway", "source", "target", "installation"))):
        raise BootstrapAdapterError(
            "GATEWAY_CHILD_PLAN_INVALID", "gateway_child_attestation",
            "The CLI result does not match the independently verified Gateway qualification.",
            error_code="BOOTSTRAP_CHILD_ATTESTATION_INVALID",
        )

    expected_execution = {
        "creates_issue": False, "creates_branch": False, "creates_commit": False,
        "creates_pull_request": False, "starts_workflow": False, "merges": False,
    }
    if child_plan.get("execution") != expected_execution:
        raise BootstrapAdapterError(
            "GATEWAY_CHILD_PLAN_INVALID", "gateway_child_execution",
            "The Gateway child plan violates the read-only execution contract.",
            error_code="BOOTSTRAP_CHILD_SCHEMA_INVALID",
        )

    files = child_plan.get("files")
    if not isinstance(files, list) or len(files) != len(expected_paths):
        raise BootstrapAdapterError(
            "GATEWAY_CHILD_PLAN_INVALID", "gateway_child_files",
            "The Gateway CLI result must contain exactly the three manifest-defined files.",
            error_code="BOOTSTRAP_CHILD_FILES_INVALID",
        )
    source_by_path = {
        item.get("path"): item for item in source_files if isinstance(item, dict)
    }
    seen: set[str] = set()
    file_manifest: list[dict[str, str]] = []
    for item in files:
        if not isinstance(item, dict) or set(item) != {"path", "mode", "content", "sha256"}:
            raise BootstrapAdapterError(
                "GATEWAY_CHILD_PLAN_INVALID", "gateway_child_files",
                "A Gateway child file entry has an invalid schema.",
                error_code="BOOTSTRAP_CHILD_FILES_INVALID",
            )
        path, mode, content, digest = (
            item.get("path"), item.get("mode"), item.get("content"), item.get("sha256")
        )
        if (not isinstance(path, str) or path not in expected_paths or path in seen
                or mode != "100644" or not isinstance(content, str)
                or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise BootstrapAdapterError(
                "GATEWAY_CHILD_PLAN_INVALID", "gateway_child_files",
                "A Gateway child file path, mode, content, or digest is invalid.",
                error_code="BOOTSTRAP_CHILD_FILES_INVALID",
            )
        encoded = content.encode("utf-8")
        if hashlib.sha256(encoded).hexdigest() != digest:
            raise BootstrapAdapterError(
                "GATEWAY_CHILD_PLAN_INVALID", "gateway_child_digest",
                "A Gateway child file changed after its digest was computed.",
                error_code="BOOTSTRAP_CHILD_FILES_INVALID",
            )
        source = source_by_path.get(path)
        if (not isinstance(source, dict)
                or source.get("source_path") != expected_paths[path]
                or source.get("owner") != "externally-managed"
                or source.get("mode") != mode
                or source.get("sha256") != digest
                or not isinstance(source.get("content"), bytes)
                or source["content"] != encoded
                or hashlib.sha256(source["content"]).hexdigest() != digest):
            raise BootstrapAdapterError(
                "GATEWAY_CHILD_PLAN_INVALID", "gateway_child_source_readback",
                "The CLI file content or digest differs from the independently read pinned Gateway source.",
                error_code="BOOTSTRAP_CHILD_FILES_INVALID",
            )
        seen.add(path)
        file_manifest.append({"path": path, "mode": mode, "sha256": digest})

    if seen != set(expected_paths):
        raise BootstrapAdapterError(
            "GATEWAY_CHILD_PLAN_INVALID", "gateway_child_files",
            "The Gateway CLI result is missing a manifest-defined child file.",
            error_code="BOOTSTRAP_CHILD_FILES_INVALID",
        )
    if file_manifest != sorted(file_manifest, key=lambda item: item["path"]):
        raise BootstrapAdapterError(
            "GATEWAY_CHILD_PLAN_INVALID", "gateway_child_files",
            "The Gateway CLI file manifest is not in canonical path order.",
            error_code="BOOTSTRAP_CHILD_FILES_INVALID",
        )
    expected_digest = {"algorithm": "sha256", "value": _canonical_sha256(file_manifest)}
    if child_plan.get("files_digest") != expected_digest:
        raise BootstrapAdapterError(
            "GATEWAY_CHILD_PLAN_INVALID", "gateway_child_manifest_digest",
            "The Gateway CLI aggregate file-manifest digest does not match the Parent recomputation.",
            error_code="BOOTSTRAP_CHILD_FILES_INVALID",
        )


def _run_pinned_gateway_child_cli(
    gateway_source: dict[str, Any],
    request_document: dict[str, Any],
    child_files: list[dict[str, Any]],
    *,
    child_app_token: str,
) -> dict[str, Any]:
    """Execute BOOTSTRAP_CHILD from a detached checkout of the exact Gateway commit."""
    if not isinstance(child_app_token, str) or not child_app_token:
        raise BootstrapAdapterError("GATEWAY_CHILD_TOKEN_UNAVAILABLE", "gateway_child_auth", "A separately minted read-only target App token is required for Gateway Child execution.", error_code="GATEWAY_CHILD_TOKEN_UNAVAILABLE")
    repository = gateway_source.get("repository")
    commit = gateway_source.get("commit")
    if (not isinstance(repository, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository)
            or gateway_source.get("visibility") != "public"
            or not isinstance(commit, str) or not SHA_RE.fullmatch(commit)):
        raise BootstrapAdapterError(
            "GATEWAY_SOURCE_INVALID", "gateway_child_checkout",
            "The configured Gateway source must be a public repository pinned to an immutable commit.",
            error_code="GATEWAY_REF_NOT_VERIFIED",
        )

    with tempfile.TemporaryDirectory(prefix="gateway-bootstrap-child-") as temporary:
        root = Path(temporary) / "gateway"
        commands = (
            ["git", "clone", "--no-checkout", "--filter=blob:none",
             f"https://github.com/{repository}.git", str(root)],
            ["git", "-C", str(root), "fetch", "--depth=1", "origin", commit],
            ["git", "-C", str(root), "checkout", "--detach", commit],
        )
        for command in commands:
            try:
                completed = subprocess.run(
                    command, capture_output=True, text=True, check=False, timeout=120
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise BootstrapAdapterError(
                    "GATEWAY_SOURCE_INVALID", "gateway_child_checkout",
                    "The exact pinned Gateway source checkout could not be prepared.",
                    error_code="GATEWAY_CHILD_CHECKOUT_FAILED",
                ) from exc
            if completed.returncode != 0:
                raise BootstrapAdapterError(
                    "GATEWAY_SOURCE_INVALID", "gateway_child_checkout",
                    "The exact pinned Gateway source checkout could not be prepared.",
                    error_code="GATEWAY_CHILD_CHECKOUT_FAILED",
                )

        try:
            head = subprocess.run(
                ["git", "-C", str(root), "rev-parse", "HEAD"],
                capture_output=True, text=True, check=False, timeout=20,
            )
            remote = subprocess.run(
                ["git", "-C", str(root), "remote", "get-url", "origin"],
                capture_output=True, text=True, check=False, timeout=20,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise BootstrapAdapterError(
                "GATEWAY_SOURCE_INVALID", "gateway_child_checkout",
                "The exact pinned Gateway source checkout could not be verified.",
                error_code="GATEWAY_CHILD_CHECKOUT_FAILED",
            ) from exc
        canonical_remote = f"https://github.com/{repository}.git"
        if (head.returncode != 0 or head.stdout.strip() != commit
                or remote.returncode != 0 or remote.stdout.strip().removesuffix(".git").lower()
                != canonical_remote.removesuffix(".git").lower()):
            raise BootstrapAdapterError(
                "GATEWAY_SOURCE_INVALID", "gateway_child_checkout",
                "The Gateway checkout identity does not match the configured immutable source revision.",
                error_code="GATEWAY_CHILD_SOURCE_SHA_MISMATCH",
            )

        request_path = Path(temporary) / "bootstrap-child-request.json"
        files_path = Path(temporary) / "bootstrap-child-files.json"
        request_path.write_text(json.dumps(request_document, ensure_ascii=False), encoding="utf-8")
        files_path.write_text(json.dumps(child_files, ensure_ascii=False), encoding="utf-8")
        child_env = os.environ.copy()
        child_env["GATEWAY_TARGET_APP_TOKEN"] = child_app_token
        try:
            completed = subprocess.run(
                [
                    sys.executable, "-m", "gateway.instance_cli",
                    "--bootstrap-child-request-json", str(request_path),
                    "--bootstrap-child-files-json", str(files_path),
                ],
                cwd=root,
                env=child_env,
                capture_output=True,
                text=True,
                check=False,
                timeout=120,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise BootstrapAdapterError(
                "GATEWAY_CHILD_EXECUTION_FAILED", "gateway_child_cli",
                "The pinned Gateway BOOTSTRAP_CHILD CLI could not be executed.",
                error_code="GATEWAY_CHILD_CLI_EXECUTION_FAILED",
            ) from exc
        try:
            result = json.loads(completed.stdout)
        except (TypeError, json.JSONDecodeError) as exc:
            raise BootstrapAdapterError(
                "GATEWAY_CHILD_EXECUTION_FAILED", "gateway_child_cli_output",
                "The pinned Gateway CLI did not return a complete JSON result.",
                error_code="BOOTSTRAP_CHILD_CLI_OUTPUT_INVALID",
            ) from exc
        if not isinstance(result, dict):
            raise BootstrapAdapterError(
                "GATEWAY_CHILD_EXECUTION_FAILED", "gateway_child_cli_output",
                "The pinned Gateway CLI result must be a JSON object.",
                error_code="BOOTSTRAP_CHILD_CLI_OUTPUT_INVALID",
            )
        if completed.returncode != 0 and result.get("qualified") is True:
            raise BootstrapAdapterError(
                "GATEWAY_CHILD_EXECUTION_FAILED", "gateway_child_cli_exit",
                "The pinned Gateway CLI returned a qualified result with a failing process status.",
                error_code="BOOTSTRAP_CHILD_CLI_EXIT_MISMATCH",
            )
        return result


def _build_child_result(
    request: GatewayRequest,
    source_root: Path,
    gateway_token: str | None,
    target_app_token: str,
    child_app_token: str,
    target_app_id: int,
    target_installation_id: int,
    target_repository_id: int,
) -> dict[str, Any]:
    """Qualify the pinned Gateway/App and execute its independently invocable child contract."""
    from .instance import (
        build_bootstrap_adoption_child_result,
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
    # The parent App token was already minted with the GH-021 operation scopes.
    # BOOTSTRAP_CHILD v1 is a separate, strictly read-only contract and keeps
    # its own minimum permission boundary regardless of the parent operation.
    child_permissions = dict(BOOTSTRAP_CHILD_REQUIRED_PERMISSIONS)
    qualification = discover_gateway_instance(
        config,
        request.repository,
        gateway_token=gateway_token,
        target_app_token=child_app_token,
        required_permissions=child_permissions,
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
    child_request = {
        "contract": {"name": "BOOTSTRAP_CHILD", "version": 1},
        "mode": "BOOTSTRAP_CHILD",
        "target": {
            "repository": request.repository,
            "repository_id": target_repository_id,
        },
        "instance_config": config,
        "required_permissions": child_permissions,
    }
    # The returned object is the CLI's parsed JSON document; do not reconstruct it.
    child_plan = _run_pinned_gateway_child_cli(gateway_source, child_request, child_files, child_app_token=child_app_token)
    if child_plan.get("qualified") is not True or child_plan.get("status") != "PREVIEW_PLAN_READY":
        error = child_plan.get("error") if isinstance(child_plan.get("error"), dict) else {}
        diagnostic = _child_cli_diagnostic(child_plan)
        summary = "The pinned Gateway BOOTSTRAP_CHILD v1 CLI did not produce a READY result."
        if diagnostic:
            summary = f"{summary} Child CLI diagnostic: {diagnostic}"
        raise BootstrapAdapterError(
            "GATEWAY_CHILD_PLAN_FAILED",
            str(error.get("stage", child_plan.get("stage", "gateway_child_cli"))),
            summary,
            error_code=str(error.get("code", child_plan.get("status", "BOOTSTRAP_CHILD_FAILED"))),
        )
    _validate_bootstrap_child_cli_result(child_plan, qualification, source_files)
    return build_bootstrap_adoption_child_result(
        qualification,
        child_plan,
        source_files,
        gateway_source=gateway_source,
        target=target_context,
        required_permissions=child_permissions,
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


def execute(
    request: GatewayRequest,
    *,
    target_app_token: str,
    child_app_token: str | None = None,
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
    if (not isinstance(child_app_token, str) or not child_app_token
            or child_app_token == target_app_token
            or os.environ.get("GATEWAY_CHILD_APP_TOKEN") != child_app_token):
        raise TaskError("a separately minted read-only target App token is required for Gateway Child execution")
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
    required_bootstrap_files = [
        "adoption.py",
        "adoption_contract.py",
        "template_update.py",
    ]
    if request.params["operation"] == "apply":
        required_bootstrap_files.append("adoption_apply.py")
    if any(not (adoption_scripts / name).is_file() for name in required_bootstrap_files):
        raise BootstrapAdapterError("SOURCE_CONTRACT_FAILED", "bootstrap_source_preflight", "Pinned Bootstrap source is missing a required adoption contract file.", error_code="SOURCE_CONTRACT_MISSING")
    sys.path.insert(0, str(scripts))
    sys.path.insert(0, str(adoption_scripts))
    try:
        import adoption
    except Exception as exc:
        raise _adapter_error(exc, "bootstrap_import") from exc

    try:
        with _bootstrap_client_context(adoption_scripts, target_app_token, request.repository, gateway_token):
            child_result = _build_child_result(
                request, root, gateway_token, target_app_token, child_app_token, target_app_id,
                target_installation_id, target_repository_id,
            )
            if "existing_pr" in params:
                from template_update import create_update_pr
                existing_pr_context = params["existing_pr"]
                if params["operation"] == "preview":
                    existing_result = create_update_pr(
                        request.repository, SOURCE_REPOSITORY, source_commit, root,
                        preview_only=True,
                        gateway_child_result=child_result,
                        existing_pr_context=existing_pr_context,
                    )
                    if not isinstance(existing_result, dict):
                        raise TaskError("existing-PR Preview returned an invalid result")
                    if existing_result.get("status") != "READY":
                        return _result("bootstrap.adoption", "error", {
                            "adoption_status": existing_result.get("status", "INVALID"),
                            "repository": request.repository,
                            "source_commit": source_commit,
                            "preview": _compact_preview(existing_result),
                            "existing_pr_context": existing_pr_context,
                            "writes_performed": False,
                            "no_writes": True,
                        })
                    existing_digest = existing_result.get("composite_plan_digest")
                    existing_base = existing_result.get("destination_base_sha")
                    existing_default = existing_result.get("default_branch")
                    if (not isinstance(existing_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", existing_digest)
                            or not isinstance(existing_base, str) or not SHA_RE.fullmatch(existing_base)
                            or not isinstance(existing_default, str) or not existing_default):
                        raise TaskError("existing-PR Preview omitted its exact digest or destination context")
                    return _result("bootstrap.adoption", "ok", {
                        "adoption_status": "READY",
                        "repository": request.repository,
                        "source_repository": SOURCE_REPOSITORY,
                        "source_commit": source_commit,
                        "default_branch": existing_default,
                        "destination_base_sha": existing_base,
                        "plan_digest": existing_digest,
                        "composite_plan_digest": existing_digest,
                        "plan_id": existing_result.get("plan_id"),
                        "plan": _compact_preview(existing_result),
                        "existing_pr_context": existing_pr_context,
                        "writes_performed": False,
                        "no_writes": True,
                    })
                commit_identity = _actor_commit_identity()
                if commit_identity is None:
                    return _result("bootstrap.adoption", "error", {
                        "adoption_status": "COMMIT_IDENTITY_UNAVAILABLE",
                        "error_category": "ACTOR_NOT_CONFIGURED",
                        "error_code": "COMMIT_IDENTITY_UNAVAILABLE",
                        "stage": "bootstrap_existing_pr_apply_preflight",
                        "summary": "The authenticated Gateway actor has no trusted commit identity mapping.",
                        "repository": request.repository,
                        "source_commit": source_commit,
                        "writes_performed": False,
                        "no_writes": True,
                    })
                try:
                    applied_existing = create_update_pr(
                        request.repository, SOURCE_REPOSITORY, source_commit, root,
                        expected_plan_digest=params["plan_digest"],
                        expected_destination_base_sha=params["destination_base_sha"],
                        gateway_child_result=child_result,
                        commit_identity=commit_identity,
                        existing_pr_context=existing_pr_context,
                        idempotency_key=params["idempotency_key"],
                    )
                except Exception as exc:
                    failure = _adapter_error(exc, "bootstrap_existing_pr_apply")
                    return _result("bootstrap.adoption", "partial", {
                        "adoption_status": "PARTIAL",
                        "error_category": failure.category,
                        "error_code": failure.error_code,
                        "stage": failure.stage,
                        "summary": failure.summary,
                        "error_type": type(exc).__name__,
                        "error_detail": _safe_exception_detail(exc),
                        "repository": request.repository,
                        "source_commit": source_commit,
                        "destination_base_sha": params["destination_base_sha"],
                        "plan_digest": params["plan_digest"],
                        "idempotency_key": params["idempotency_key"],
                        "pull_request_number": existing_pr_context["pull_request_number"],
                        "reconciliation_required": True,
                        "writes_may_have_occurred": True,
                    })
                applied_status = applied_existing.get("status") if isinstance(applied_existing, dict) else None
                if applied_status in {"EXISTING_PR_UPDATED", "EXISTING_PR_ALREADY_UPDATED"}:
                    return _result("bootstrap.adoption", "ok", {
                        "adoption_status": applied_status,
                        "repository": request.repository,
                        "source_repository": SOURCE_REPOSITORY,
                        "source_commit": source_commit,
                        "destination_base_sha": params["destination_base_sha"],
                        "plan_digest": params["plan_digest"],
                        "idempotency_key": params["idempotency_key"],
                        "pull_request_number": applied_existing.get("pull_request_number"),
                        "pull_request_url": applied_existing.get("pull_request_url"),
                        "head_sha": applied_existing.get("head_sha"),
                        "verified_paths": applied_existing.get("verified_paths", []),
                        "parent_shas": applied_existing.get("parent_shas", []),
                        "updated_existing_pull_request": applied_status == "EXISTING_PR_UPDATED",
                        "read_back_verified": True,
                        "writes_performed": applied_status == "EXISTING_PR_UPDATED",
                        "no_writes": applied_status == "EXISTING_PR_ALREADY_UPDATED",
                    })
                return _result(
                    "bootstrap.adoption",
                    "partial" if applied_status == "PARTIAL" else "error",
                    {
                        "adoption_status": applied_status or "INVALID",
                        "repository": request.repository,
                        "source_commit": source_commit,
                        "destination_base_sha": params["destination_base_sha"],
                        "plan_digest": params["plan_digest"],
                        "idempotency_key": params["idempotency_key"],
                        "result": applied_existing,
                        "writes_performed": bool(applied_existing.get("writes_performed", False)),
                        "no_writes": bool(applied_existing.get("no_writes", False)),
                        "reconciliation_required": applied_status == "PARTIAL",
                        "writes_may_have_occurred": applied_status == "PARTIAL",
                    },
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
    try:
        from adoption_apply import create_adoption_pr
        with _bootstrap_client_context(adoption_scripts, target_app_token, request.repository, gateway_token):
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
            "error_type": type(exc).__name__,
            "error_detail": _safe_exception_detail(exc),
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
    if status in {
        "STALE_PREVIEW", "STALE_DESTINATION", "BLOCKED", "BLOCKED_PREVIEW_ID_REQUIRED",
        "BLOCKED_DESTINATION_PREFLIGHT", "BLOCKED_EXISTING_BRANCH_IDENTITY",
    }:
        preflight_message = applied.get("message") if isinstance(applied, dict) else None
        safe_message_code = (
            preflight_message
            if isinstance(preflight_message, str) and re.fullmatch(r"[A-Z0-9_]{3,100}", preflight_message)
            else status
        )
        return _result("bootstrap.adoption", "error", {
            "adoption_status": status,
            "error_category": "APPLY_PREFLIGHT_FAILED",
            "error_code": safe_message_code,
            "stage": "bootstrap_apply_preflight",
            "summary": "Destination preflight blocked Apply before any mutation.",
            "repository": request.repository,
            "source_commit": source_commit,
            "destination_base_sha": params["destination_base_sha"],
            "plan_digest": digest,
            "writes_performed": False,
            "no_writes": True,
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
