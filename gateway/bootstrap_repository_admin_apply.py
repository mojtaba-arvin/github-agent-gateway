from __future__ import annotations

import ast
import base64
import re
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .api_executor import TaskError


BOOTSTRAP_RULESET_SOURCE_REPOSITORY = "mojtaba-arvin/github-repository-bootstrap"
BOOTSTRAP_RULESET_SOURCE_SHA = "7851d6633de8749b8567cd02bcc12e2fa36025fd"
BRANCH_NAME_POLICY_WORKFLOW_BLOB_SHA = "9c815d0f3c0095ce833e3f70ac67fcf4feaa782b"
BRANCH_NAME_POLICY_VALIDATOR_BLOB_SHA = "4f9001029885575760609c3309330a7c1e75cafa"
BRANCH_RULESET_NAME = "canonical-branch-naming"
BRANCH_NAME_PATTERN = (
    r"^(main|(feat|fix|test|docs|refactor|perf|ci|build|chore|audit|quality)/"
    r"issue-[1-9][0-9]*(?:-recovery-[1-9][0-9]*)?)\n?$"
)
BRANCH_NAME_VALIDATOR_PATTERN = (
    r"(?:feat|fix|test|docs|refactor|perf|ci|build|chore|audit|quality)/"
    r"issue-[1-9][0-9]*(?:-recovery-[1-9][0-9]*)?"
)
# Immutable GH-021 source registry. Never accept caller-supplied source/blob hashes.
BOOTSTRAP_BRANCH_POLICY_SOURCE_REGISTRY = {
    # Legacy v1.0.4 source and the self-adopted candidate commit both map to
    # the same exact branch-enforcement contract.
    "92b040156a49e87f9dce5b8cb03bfb64d4ae9659": {
        "source_commit": "92b040156a49e87f9dce5b8cb03bfb64d4ae9659",
        "version": "v1.0.4",
        "workflow_path": ".github/workflows/branch-name-enforcement.yml",
        "workflow_blob_sha": "9c815d0f3c0095ce833e3f70ac67fcf4feaa782b",
        "enforcer_path": "scripts/enforce_branch_name.py",
        "enforcer_blob_sha": "4f9001029885575760609c3309330a7c1e75cafa",
    },
    "7851d6633de8749b8567cd02bcc12e2fa36025fd": {
        "source_commit": "7851d6633de8749b8567cd02bcc12e2fa36025fd",
        "version": "v1.0.4",
        "workflow_path": ".github/workflows/branch-name-enforcement.yml",
        "workflow_blob_sha": "9c815d0f3c0095ce833e3f70ac67fcf4feaa782b",
        "enforcer_path": "scripts/enforce_branch_name.py",
        "enforcer_blob_sha": "4f9001029885575760609c3309330a7c1e75cafa",
    },
    "8c2fb383426f0c8123d285a7e80034011f2c8adf": {
        "source_commit": "8c2fb383426f0c8123d285a7e80034011f2c8adf",
        "version": "v1.2.3",
        "workflow_path": ".github/workflows/branch-name-enforcement.yml",
        "workflow_blob_sha": "4847e872fc6d97848e82336e342cf9288422376b",
        "enforcer_path": "scripts/enforce_branch_name.py",
        "enforcer_blob_sha": "aadc0be8f79c9d4465ae47b85ab75937639feff4",
        "loader_path": "scripts/branch_name_policy.py",
        "loader_blob_sha": "1c00ec2016c230f80841cbe9f82f0e2f7fd5f95f",
    },
}

# This inventory mirrors the Bootstrap branch-policy attestation v1 contract.
# It is deliberately explicit: an unbound support/enforcement path fails closed.
BRANCH_POLICY_ATTESTATION_PATHS = (
    "scripts/check_branch_name.py",
    "scripts/validate_branch_name.py",
    "scripts/branch_name_policy.py",
    "scripts/policy.py",
    "scripts/agent_branch_name_hook.py",
    "scripts/enforce_branch_name.py",
    "scripts/github-repository-bootstrap/pending_actions.py",
    "branch-policy.json",
    ".github/branch-policy.json",
    "docs/branch-naming-policy.md",
    "docs/architecture/branch-naming-agent-enforcement.md",
    "docs/migrations/1.0.0-branch-naming.md",
    ".agents/skills/branch-naming/SKILL.md",
    "docs/governance/branch-naming.md",
    "docs/governance/branch-naming-policy.md",
    "docs/governance/branch-and-commit-policy.md",
    ".github/workflows/branch-name-enforcement.yml",
    ".github/hooks/branch-name-enforcement.json",
    ".codex/hooks.json",
)

BRANCH_POLICY_ATTESTATION_VALIDATOR_PATHS = frozenset({
    "scripts/validate_branch_name.py",
    "scripts/policy.py",
    "scripts/check_branch_name.py",
})

TRUSTED_PR_GATE_APP_ID = 15368
TRUSTED_PR_GATE_APP_SLUG = "github-actions"


def _repo_path(repository: str) -> str:
    if not isinstance(repository, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise TaskError("target repository is invalid")
    return f"/repos/{repository}"


def verify_initiating_admin(
    client: Any,
    *,
    repository: str,
    repository_id: int,
    actor_id: int,
    actor_login: str,
) -> dict[str, Any]:
    """Verify the exact initiating human is an effective repository administrator."""
    if type(repository_id) is not int or repository_id <= 0:
        raise TaskError("target repository ID is unavailable")
    if type(actor_id) is not int or actor_id <= 0:
        raise TaskError("initiating human actor ID is unavailable")
    login = actor_login.strip() if isinstance(actor_login, str) else ""
    if not login or "/" in login:
        raise TaskError("initiating human actor login is unavailable")
    permission = client.get(
        f"{_repo_path(repository)}/collaborators/{quote(login, safe='')}/permission"
    )
    user = permission.get("user") if isinstance(permission, dict) else None
    if (
        not isinstance(user, dict)
        or user.get("id") != actor_id
        or str(user.get("login", "")).casefold() != login.casefold()
        or permission.get("permission") != "admin"
    ):
        raise TaskError("initiating human does not have verified effective admin permission on the target repository")
    return {
        "actor_id": actor_id,
        "actor_login": login,
        "permission": "admin",
        "repository_id": repository_id,
    }


def load_pinned_branch_policy(source_root: str | Path) -> dict[str, str]:
    """Read the exact branch policy constants from the pinned Bootstrap release checkout."""
    root = Path(source_root).resolve()
    try:
        head = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            check=True, capture_output=True, text=True, timeout=15,
        ).stdout.strip()
        remote = subprocess.run(
            ["git", "-C", str(root), "remote", "get-url", "origin"],
            check=True, capture_output=True, text=True, timeout=15,
        ).stdout.strip().lower()
        script = root / "scripts/github-repository-bootstrap/bootstrap.sh"
        source_text = script.read_text(encoding="utf-8")
        marker = "<<'PY'\n"
        start = source_text.find(marker)
        end = source_text.rfind("\nPY")
        if start < 0 or end <= start:
            raise ValueError("Bootstrap shell wrapper does not contain its Python policy block")
        python_source = source_text[start + len(marker):end]
        tree = ast.parse(python_source, filename=str(script))
    except Exception as exc:
        raise TaskError("pinned Bootstrap branch-policy source is unavailable or unreadable") from exc

    if head != BOOTSTRAP_RULESET_SOURCE_SHA:
        raise TaskError("Bootstrap branch-policy checkout does not match the immutable source SHA")
    if remote not in {
        "https://github.com/mojtaba-arvin/github-repository-bootstrap.git",
        "https://github.com/mojtaba-arvin/github-repository-bootstrap",
        "git@github.com:mojtaba-arvin/github-repository-bootstrap.git",
    }:
        raise TaskError("Bootstrap branch-policy checkout origin is not the canonical repository")

    values: dict[str, Any] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in {"BRANCH_RULESET_NAME", "BRANCH_NAME_PATTERN"}:
                    values[target.id] = ast.literal_eval(node.value)
    ruleset_name = values.get("BRANCH_RULESET_NAME")
    pattern = values.get("BRANCH_NAME_PATTERN")
    if ruleset_name != BRANCH_RULESET_NAME or pattern != BRANCH_NAME_PATTERN:
        raise TaskError("pinned Bootstrap source branch policy differs from the Gateway contract")
    return {
        "source_repository": BOOTSTRAP_RULESET_SOURCE_REPOSITORY,
        "source_commit": head,
        "ruleset_name": ruleset_name,
        "branch_name_pattern": pattern,
    }


def branch_name_metadata_supported(client: Any, target: dict[str, Any]) -> dict[str, str]:
    """Mirror Bootstrap's Enterprise-only branch_name_pattern Ruleset capability check."""
    owner = target.get("owner") if isinstance(target.get("owner"), dict) else {}
    owner_login = owner.get("login")
    owner_type = owner.get("type")
    if not isinstance(owner_login, str) or not owner_login:
        return {"mode": "UNKNOWN", "reason": "TARGET_OWNER_IDENTITY_UNAVAILABLE"}
    if owner_type == "User":
        return {"mode": "POST_CREATE_CLEANUP", "reason": "PERSONAL_ACCOUNT_RULESET_UNSUPPORTED"}
    if owner_type != "Organization":
        return {"mode": "POST_CREATE_CLEANUP", "reason": "OWNER_TYPE_NOT_ENTERPRISE_ORGANIZATION"}
    try:
        organization = client.get(f"/orgs/{quote(owner_login, safe='')}")
    except Exception:
        return {"mode": "POST_CREATE_CLEANUP", "reason": "ORGANIZATION_PLAN_UNVERIFIED"}
    plan = organization.get("plan") if isinstance(organization, dict) else None
    plan_name = plan.get("name") if isinstance(plan, dict) else None
    if plan_name in {"enterprise", "enterprise_cloud"}:
        return {"mode": "RULESET", "reason": "ENTERPRISE_BRANCH_NAME_METADATA_SUPPORTED"}
    return {"mode": "POST_CREATE_CLEANUP", "reason": "NON_ENTERPRISE_ORGANIZATION"}


def verify_initialization_pr(
    client: Any,
    *,
    repository: str,
    repository_id: int,
    default_branch: str,
    pr_number: int,
    expected_head_sha: str,
    branch_name_pattern: str = BRANCH_NAME_PATTERN,
) -> dict[str, Any]:
    """Verify the exact open initialization PR and its trusted, successful PR gate."""
    if type(pr_number) is not int or pr_number <= 0:
        raise TaskError("initialization PR number is invalid")
    if not isinstance(expected_head_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", expected_head_sha):
        raise TaskError("initialization PR head SHA is invalid")
    pull = client.get(f"{_repo_path(repository)}/pulls/{pr_number}")
    if not isinstance(pull, dict):
        raise TaskError("initialization PR response is not an object")
    base = pull.get("base") if isinstance(pull.get("base"), dict) else {}
    head = pull.get("head") if isinstance(pull.get("head"), dict) else {}
    base_repo = base.get("repo") if isinstance(base.get("repo"), dict) else {}
    head_repo = head.get("repo") if isinstance(head.get("repo"), dict) else {}
    head_ref = head.get("ref")
    head_sha = head.get("sha")
    if pull.get("state") != "open" or pull.get("merged") is True:
        raise TaskError("initialization PR must remain open and unmerged until Ruleset verification")
    if (
        base.get("ref") != default_branch
        or str(base_repo.get("full_name", "")).casefold() != repository.casefold()
        or base_repo.get("id") != repository_id
    ):
        raise TaskError("initialization PR base is not the exact target repository default branch")
    if (
        str(head_repo.get("full_name", "")).casefold() != repository.casefold()
        or head_repo.get("id") != repository_id
        or head_sha != expected_head_sha
    ):
        raise TaskError("initialization PR head repository or SHA does not match the exact expected target")
    if not isinstance(head_ref, str) or re.fullmatch(branch_name_pattern, head_ref) is None:
        raise TaskError("initialization PR head branch does not match the pinned canonical Bootstrap branch policy")

    response = client.get(
        f"{_repo_path(repository)}/commits/{expected_head_sha}/check-runs?per_page=100"
    )
    if not isinstance(response, dict) or not isinstance(response.get("check_runs"), list):
        raise TaskError("initialization PR check-run inventory is unavailable")
    check_runs = response["check_runs"]
    if response.get("total_count") != len(check_runs):
        raise TaskError("initialization PR check-run inventory is incomplete")
    candidates = [
        item for item in check_runs
        if item.get("name") == "PR gate" and item.get("head_sha") == expected_head_sha
    ]
    if not candidates:
        return {
            "status": "PENDING",
            "reason": "EXACT_HEAD_PR_GATE_NOT_YET_PRESENT",
            "pull_request_number": pr_number,
            "head_sha": expected_head_sha,
            "head_ref": head_ref,
        }
    latest = max(candidates, key=lambda item: int(item.get("id") or 0))
    app = latest.get("app") if isinstance(latest.get("app"), dict) else {}
    if app.get("id") != TRUSTED_PR_GATE_APP_ID or app.get("slug") != TRUSTED_PR_GATE_APP_SLUG:
        raise TaskError("initialization PR gate check-run is not from the trusted GitHub Actions application")
    if latest.get("status") != "completed":
        return {
            "status": "PENDING",
            "reason": "EXACT_HEAD_PR_GATE_IN_PROGRESS",
            "pull_request_number": pr_number,
            "head_sha": expected_head_sha,
            "head_ref": head_ref,
        }
    if latest.get("conclusion") != "success":
        raise TaskError("initialization PR gate did not succeed for the exact PR head SHA")
    return {
        "status": "VERIFIED",
        "pull_request_number": pr_number,
        "head_sha": expected_head_sha,
        "head_ref": head_ref,
        "check_run_id": latest.get("id"),
        "check_run_app": TRUSTED_PR_GATE_APP_SLUG,
        "check_run_conclusion": latest.get("conclusion"),
        "default_branch": default_branch,
    }


def verify_post_create_guard(
    client: Any,
    *,
    repository: str,
    repository_id: int,
    actor_id: int,
    actor_login: str,
    pr_number: int,
    expected_head_sha: str,
    source_root: str | Path,
) -> dict[str, Any]:
    """Verify the exact Bootstrap post-create guard for personal/non-Enterprise repositories."""
    data: dict[str, Any] = {
        "target_repository": repository,
        "target_repository_id": repository_id,
        "initialization_pr_number": pr_number,
        "initialization_pr_head_sha": expected_head_sha,
        "enforcement_mode": "POST_CREATE_CLEANUP",
        "pre_create_blocking": False,
        "ruleset_name": BRANCH_RULESET_NAME,
        "ruleset_readback_verified": False,
        "writes_performed": False,
        "no_writes": True,
    }
    try:
        source = load_pinned_branch_policy(source_root)
        target = client.get(_repo_path(repository))
        if (
            not isinstance(target, dict)
            or str(target.get("full_name", "")).casefold() != repository.casefold()
            or target.get("id") != repository_id
        ):
            raise TaskError("target repository identity changed before post-create guard verification")
        default_branch = target.get("default_branch")
        if not isinstance(default_branch, str) or not default_branch:
            raise TaskError("target repository default branch is unavailable")
        capability = branch_name_metadata_supported(client, target)
        if capability.get("mode") != "POST_CREATE_CLEANUP":
            raise TaskError("post-create cleanup is not the selected enforcement mode for this target")
        admin = verify_initiating_admin(
            client, repository=repository, repository_id=repository_id,
            actor_id=actor_id, actor_login=actor_login,
        )
        gate = verify_initialization_pr(
            client, repository=repository, repository_id=repository_id,
            default_branch=default_branch, pr_number=pr_number,
            expected_head_sha=expected_head_sha,
            branch_name_pattern=source["branch_name_pattern"],
        )
        data["initiating_actor"] = admin
        data["initialization_pr_gate"] = gate
        data["bootstrap_policy_source"] = source
        if gate["status"] != "VERIFIED":
            data.update({
                "adoption_status": "INITIALIZATION_PR_GATE_PENDING",
                "reason": gate.get("reason", "EXACT_HEAD_PR_GATE_NOT_VERIFIED"),
            })
            return {
                "operation": "bootstrap.adoption",
                "status": "partial",
                "data": data,
                "errors": [{"code": gate.get("reason", "PR_GATE_PENDING")}],
                "mutation_evidence": list(getattr(client, "mutation_evidence", [])),
            }

        verified_files = []
        for relative_path in (
            ".github/workflows/branch-name-enforcement.yml",
            "scripts/enforce_branch_name.py",
        ):
            source_file = Path(source_root) / relative_path
            if not source_file.is_file():
                raise TaskError(f"pinned Bootstrap source is missing {relative_path}")
            response = client.get(
                f"{_repo_path(repository)}/contents/{relative_path}?ref={expected_head_sha}"
            )
            if (
                not isinstance(response, dict)
                or response.get("encoding") != "base64"
                or not isinstance(response.get("content"), str)
            ):
                raise TaskError(f"initialization PR does not expose a readable {relative_path}")
            try:
                target_bytes = base64.b64decode(response["content"], validate=True)
            except Exception as exc:
                raise TaskError(f"initialization PR {relative_path} content is malformed") from exc
            source_bytes = source_file.read_bytes()
            if target_bytes != source_bytes:
                raise TaskError(f"initialization PR {relative_path} differs from the pinned Bootstrap source")
            verified_files.append({
                "path": relative_path,
                "blob_sha": response.get("sha"),
                "content_matches_pinned_source": True,
            })
        data.update({
            "adoption_status": "POST_CREATE_CLEANUP_VERIFIED",
            "post_create_cleanup_verified": True,
            "verified_files": verified_files,
            "writes_performed": False,
            "no_writes": True,
        })
        return {
            "operation": "bootstrap.adoption",
            "status": "ok",
            "data": data,
            "errors": [],
            "mutation_evidence": list(getattr(client, "mutation_evidence", [])),
        }
    except Exception as exc:
        data.update({
            "adoption_status": "BLOCKED_POST_CREATE_GUARD_NOT_VERIFIED",
            "reason": " ".join(str(exc).split())[:400],
            "post_create_cleanup_verified": False,
            "writes_performed": False,
            "no_writes": True,
        })
        return {
            "operation": "bootstrap.adoption",
            "status": "error",
            "data": data,
            "errors": [{"code": "POST_CREATE_GUARD_VERIFICATION_FAILED"}],
            "mutation_evidence": list(getattr(client, "mutation_evidence", [])),
        }


def _expected_ruleset(pattern: str) -> dict[str, Any]:
    return {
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
                "pattern": pattern,
            },
        }],
        "bypass_actors": [],
    }


def _matches_ruleset(actual: Any, expected: dict[str, Any]) -> bool:
    if not isinstance(actual, dict):
        return False
    return all(actual.get(key) == expected[key] for key in (
        "name", "target", "enforcement", "conditions", "rules", "bypass_actors"
    ))


def execute(
    *,
    client: Any,
    repository: str,
    repository_id: int,
    actor_id: int,
    actor_login: str,
    pr_number: int,
    expected_head_sha: str,
    source_root: str | Path,
) -> dict[str, Any]:
    """Apply the canonical branch Ruleset after exact-head PR gate success, then read it back."""
    data: dict[str, Any] = {
        "target_repository": repository,
        "target_repository_id": repository_id,
        "initialization_pr_number": pr_number,
        "initialization_pr_head_sha": expected_head_sha,
        "ruleset_name": BRANCH_RULESET_NAME,
        "writes_performed": False,
        "no_writes": True,
    }
    try:
        source = load_pinned_branch_policy(source_root)
        data["bootstrap_policy_source"] = source
        target = client.get(_repo_path(repository))
        if (
            not isinstance(target, dict)
            or str(target.get("full_name", "")).casefold() != repository.casefold()
            or target.get("id") != repository_id
        ):
            raise TaskError("target repository identity changed before Ruleset application")
        default_branch = target.get("default_branch")
        if not isinstance(default_branch, str) or not default_branch:
            raise TaskError("target repository default branch is unavailable")
        capability = branch_name_metadata_supported(client, target)
        if capability.get("mode") != "RULESET":
            raise TaskError(
                "branch_name_pattern Ruleset is unsupported for this account; use the verified post-create cleanup guard"
            )
        admin = verify_initiating_admin(
            client, repository=repository, repository_id=repository_id,
            actor_id=actor_id, actor_login=actor_login,
        )
        gate = verify_initialization_pr(
            client, repository=repository, repository_id=repository_id,
            default_branch=default_branch, pr_number=pr_number,
            expected_head_sha=expected_head_sha,
            branch_name_pattern=source["branch_name_pattern"],
        )
        data["initiating_actor"] = admin
        data["initialization_pr_gate"] = gate
        if gate["status"] != "VERIFIED":
            data.update({
                "adoption_status": "INITIALIZATION_PR_GATE_PENDING",
                "reason": gate.get("reason", "EXACT_HEAD_PR_GATE_NOT_VERIFIED"),
            })
            return {
                "operation": "bootstrap.adoption",
                "status": "partial",
                "data": data,
                "errors": [{"code": gate.get("reason", "PR_GATE_PENDING")}],
                "mutation_evidence": list(getattr(client, "mutation_evidence", [])),
            }

        expected = _expected_ruleset(source["branch_name_pattern"])
        rulesets = client.paginate(f"{_repo_path(repository)}/rulesets?per_page=100")
        existing = [item for item in rulesets if item.get("name") == BRANCH_RULESET_NAME]
        if len(existing) > 1:
            raise TaskError("multiple canonical-branch-naming Rulesets exist; refusing to choose or overwrite")
        if existing:
            ruleset_id = existing[0].get("id")
            if type(ruleset_id) is not int or ruleset_id <= 0:
                raise TaskError("existing canonical-branch-naming Ruleset ID is invalid")
            detail = client.get(f"{_repo_path(repository)}/rulesets/{ruleset_id}")
            if not _matches_ruleset(detail, expected):
                data.update({
                    "adoption_status": "BLOCKED_RULESET_CONFLICT",
                    "existing_ruleset_id": ruleset_id,
                })
                return {
                    "operation": "bootstrap.adoption",
                    "status": "error",
                    "data": data,
                    "errors": [{"code": "EXISTING_RULESET_CONFLICT"}],
                    "mutation_evidence": list(getattr(client, "mutation_evidence", [])),
                }
            data.update({
                "adoption_status": "ALREADY_CONFIGURED",
                "ruleset_id": ruleset_id,
                "ruleset_readback_verified": True,
                "ruleset": detail,
                "writes_performed": bool(getattr(client, "mutation_succeeded", False)),
                "no_writes": not bool(getattr(client, "mutation_succeeded", False)),
            })
            return {
                "operation": "bootstrap.adoption",
                "status": "ok",
                "data": data,
                "errors": [],
                "mutation_evidence": list(getattr(client, "mutation_evidence", [])),
            }

        created, _ = client.request("POST", f"{_repo_path(repository)}/rulesets", expected)
        ruleset_id = created.get("id") if isinstance(created, dict) else None
        if type(ruleset_id) is not int or ruleset_id <= 0:
            raise TaskError("Ruleset creation response did not contain a valid Ruleset ID")
        detail = client.get(f"{_repo_path(repository)}/rulesets/{ruleset_id}")
        if not _matches_ruleset(detail, expected):
            data.update({
                "adoption_status": "UNKNOWN_RULESET_READBACK",
                "ruleset_id": ruleset_id,
                "writes_performed": True,
                "no_writes": False,
            })
            return {
                "operation": "bootstrap.adoption",
                "status": "partial",
                "data": data,
                "errors": [{"code": "RULESET_READBACK_MISMATCH"}],
                "mutation_evidence": list(getattr(client, "mutation_evidence", [])),
            }
        data.update({
            "adoption_status": "APPLIED_VERIFIED",
            "ruleset_id": ruleset_id,
            "ruleset_readback_verified": True,
            "ruleset": detail,
            "writes_performed": True,
            "no_writes": False,
        })
        return {
            "operation": "bootstrap.adoption",
            "status": "ok",
            "data": data,
            "errors": [],
            "mutation_evidence": list(getattr(client, "mutation_evidence", [])),
        }
    except Exception as exc:
        mutation_evidence = list(getattr(client, "mutation_evidence", []))
        mutation_succeeded = bool(getattr(client, "mutation_succeeded", False))
        data.update({
            "adoption_status": "UNKNOWN_RULESET_STATE" if mutation_succeeded else "BLOCKED_RULESET_NOT_CONFIGURED",
            "reason": " ".join(str(exc).split())[:400],
            "writes_performed": mutation_succeeded,
            "no_writes": not mutation_succeeded,
        })
        return {
            "operation": "bootstrap.adoption",
            "status": "partial" if mutation_succeeded else "error",
            "data": data,
            "errors": [{"code": "RULESET_APPLY_FAILED", "message": " ".join(str(exc).split())[:400]}],
            "mutation_evidence": mutation_evidence,
        }
