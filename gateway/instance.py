"""Fail-closed Gateway instance qualification and Bootstrap child handshake.

The caller supplies snapshots fetched from authenticated GitHub APIs. This module
validates those snapshots; it never guesses a repository, performs network I/O,
or treats operator assertions as live evidence.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
VISIBILITIES = {"public", "private", "internal"}

GATEWAY_INSTANCE_UNCONFIGURED = "GATEWAY_INSTANCE_UNCONFIGURED"
GATEWAY_INSTANCE_NOT_FOUND = "GATEWAY_INSTANCE_NOT_FOUND"
GATEWAY_IDENTITY_MISMATCH = "GATEWAY_IDENTITY_MISMATCH"
GATEWAY_VISIBILITY_NOT_ALLOWED = "GATEWAY_VISIBILITY_NOT_ALLOWED"
GATEWAY_REF_NOT_VERIFIED = "GATEWAY_REF_NOT_VERIFIED"
GATEWAY_SKILL_VERSION_MISMATCH = "GATEWAY_SKILL_VERSION_MISMATCH"
GATEWAY_INSTALLATION_NOT_VERIFIED = "GATEWAY_INSTALLATION_NOT_VERIFIED"
GATEWAY_PERMISSION_INSUFFICIENT = "GATEWAY_PERMISSION_INSUFFICIENT"


def _failure(code: str, message: str, *, stage: str) -> dict[str, Any]:
    return {"qualified": False, "status": code, "stage": stage, "message": message}


def _valid_config(config: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if not isinstance(config, dict) or config.get("schema_version") != 1:
        return None, _failure(GATEWAY_INSTANCE_UNCONFIGURED,
            "Provide an explicit operator-selected Gateway repository, repository ID, immutable ref, visibility, and Skill version.",
            stage="operator_configuration")
    repository = config.get("gateway_repository")
    repository_id = config.get("gateway_repository_id")
    ref = config.get("gateway_ref")
    visibility = config.get("gateway_visibility")
    skill_version = config.get("gateway_skill_version")
    if repository is None or repository_id is None or ref is None or visibility is None or skill_version is None:
        return None, _failure(GATEWAY_INSTANCE_UNCONFIGURED,
            "Gateway instance configuration is incomplete; select and qualify an instance explicitly. No upstream or owner-based default is used.",
            stage="operator_configuration")
    if not isinstance(repository, str) or not REPOSITORY_RE.fullmatch(repository):
        return None, _failure(GATEWAY_INSTANCE_UNCONFIGURED,
            "gateway_repository must be an explicit owner/repository locator.", stage="operator_configuration")
    if type(repository_id) is not int or repository_id <= 0:
        return None, _failure(GATEWAY_INSTANCE_UNCONFIGURED,
            "gateway_repository_id must be a positive numeric GitHub repository ID.", stage="operator_configuration")
    if not isinstance(ref, str) or not SHA_RE.fullmatch(ref):
        return None, _failure(GATEWAY_REF_NOT_VERIFIED,
            "gateway_ref must be a full lowercase 40-character commit SHA.", stage="operator_configuration")
    if visibility not in VISIBILITIES:
        return None, _failure(GATEWAY_VISIBILITY_NOT_ALLOWED,
            "gateway_visibility must be public, private, or internal.", stage="operator_configuration")
    if not isinstance(skill_version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.-]+)?", skill_version):
        return None, _failure(GATEWAY_SKILL_VERSION_MISMATCH,
            "gateway_skill_version must be an explicit semantic version.", stage="operator_configuration")
    return config, None


def qualify_gateway_instance(config: Any, evidence: Any, *, required_permissions: dict[str, str] | None = None) -> dict[str, Any]:
    """Qualify the selected Gateway and target from live, authenticated API snapshots.

    Evidence keys: gateway_repository, gateway_commit, gateway_skill_version,
    target_repository, target_installation. Missing evidence is never interpreted
    as success. The caller must fetch the repository by immutable ID and verify
    that the installation snapshot belongs to the exact target repository.
    """
    normalized, failure = _valid_config(config)
    if failure:
        return failure
    if not isinstance(evidence, dict):
        return _failure(GATEWAY_INSTANCE_NOT_FOUND, "Live GitHub qualification evidence is unavailable.", stage="discovery")

    gateway = evidence.get("gateway_repository")
    if not isinstance(gateway, dict):
        return _failure(GATEWAY_INSTANCE_NOT_FOUND, "The configured Gateway repository could not be resolved.", stage="discovery")
    if type(gateway.get("id")) is not int or gateway.get("id") != normalized["gateway_repository_id"]:
        return _failure(GATEWAY_IDENTITY_MISMATCH, "Resolved Gateway repository ID does not match the operator-selected instance.", stage="identity")
    canonical_name = gateway.get("full_name")
    if not isinstance(canonical_name, str) or not REPOSITORY_RE.fullmatch(canonical_name):
        return _failure(GATEWAY_IDENTITY_MISMATCH, "GitHub did not return a valid canonical Gateway repository name.", stage="identity")
    live_visibility = gateway.get("visibility")
    if live_visibility not in VISIBILITIES or live_visibility != normalized["gateway_visibility"]:
        return _failure(GATEWAY_VISIBILITY_NOT_ALLOWED, "Live Gateway visibility does not match the operator's expected visibility.", stage="visibility")

    commit = evidence.get("gateway_commit")
    if not isinstance(commit, dict) or commit.get("sha") != normalized["gateway_ref"]:
        return _failure(GATEWAY_REF_NOT_VERIFIED, "The configured immutable Gateway ref could not be verified against the resolved repository.", stage="source_revision")
    skill_version = evidence.get("gateway_skill_version")
    if skill_version != normalized["gateway_skill_version"]:
        return _failure(GATEWAY_SKILL_VERSION_MISMATCH, "The Skill version at the pinned Gateway ref does not match the operator's Skill lock.", stage="skill_version")

    target = evidence.get("target_repository")
    if (not isinstance(target, dict) or type(target.get("id")) is not int or target["id"] <= 0\n            or not isinstance(target.get("full_name"), str) or not REPOSITORY_RE.fullmatch(target["full_name"])):
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED, "The exact target repository identity and visibility could not be verified.", stage="target_qualification")
    target_visibility = target.get("visibility")
    if target_visibility not in VISIBILITIES:
        return _failure(GATEWAY_VISIBILITY_NOT_ALLOWED, "Target visibility is unknown; no request metadata may be submitted.", stage="target_visibility")
    if live_visibility == "public" and target_visibility != "public":
        return _failure(GATEWAY_VISIBILITY_NOT_ALLOWED, "A public Gateway may only serve positively verified public targets.", stage="target_visibility")

    installation = evidence.get("target_installation")
    if not isinstance(installation, dict) or installation.get("installed") is not True:
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED, "The Gateway App installation on the exact target repository is not verified.", stage="app_installation")
    if type(installation.get("repository_id")) is not int or installation.get("repository_id") != target["id"]:
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED, "The App installation evidence belongs to a different target repository.", stage="app_installation")

    required = required_permissions or {}
    granted = installation.get("permissions")
    if not isinstance(granted, dict):
        return _failure(GATEWAY_PERMISSION_INSUFFICIENT, "The target App permission grant could not be verified.", stage="app_permissions")
    levels = {"read": 1, "write": 2, "admin": 3}
    for permission, minimum in required.items():
        actual = granted.get(permission)
        if minimum not in levels or actual not in levels or levels[actual] < levels[minimum]:
            return _failure(GATEWAY_PERMISSION_INSUFFICIENT,
                f"The Gateway App lacks the required {permission}: {minimum} grant on the exact target repository.",
                stage="app_permissions")

    return {
        "qualified": True,
        "status": "GATEWAY_INSTANCE_QUALIFIED",
        "gateway": {
            "repository_id": normalized["gateway_repository_id"],
            "repository": canonical_name,
            "visibility": live_visibility,
            "ref": normalized["gateway_ref"],
            "skill_version": skill_version,
        },
        "target": {
            "repository_id": target["id"],
            "repository": target.get("full_name"),
            "visibility": target_visibility,
        },
        "installation": {"verified": True, "permissions": dict(granted)},
    }


def build_bootstrap_child_result(qualification: dict[str, Any], files: list[dict[str, Any]]) -> dict[str, Any]:
    """Return a plan-only child result; Bootstrap owns every Git write and PR action."""
    if not isinstance(qualification, dict) or qualification.get("qualified") is not True:
        status = qualification.get("status", GATEWAY_INSTANCE_UNCONFIGURED) if isinstance(qualification, dict) else GATEWAY_INSTANCE_UNCONFIGURED
        return {"mode": "BOOTSTRAP_CHILD", "status": status, "qualified": False, "files": []}
    if not isinstance(files, list) or any(
        not isinstance(item, dict)
        or not isinstance(item.get("path"), str)
        or not item["path"].startswith(".github/")
        or not isinstance(item.get("content"), str)
        or not isinstance(item.get("sha256"), str)
        or not DIGEST_RE.fullmatch(item["sha256"])
        or hashlib.sha256(item["content"].encode("utf-8")).hexdigest() != item["sha256"]
        for item in files
    ):
        raise ValueError("Bootstrap child file plan must contain .github paths, exact contents, and SHA-256 digests")
    return {
        "mode": "BOOTSTRAP_CHILD",
        "status": "PREVIEW_PLAN_READY",
        "qualified": True,
        "gateway": qualification["gateway"],
        "target": qualification["target"],
        "files": files,
        "execution": {
            "creates_issue": False,
            "creates_branch": False,
            "creates_commit": False,
            "creates_pull_request": False,
            "starts_workflow": False,
            "merges": False,
        },
    }
