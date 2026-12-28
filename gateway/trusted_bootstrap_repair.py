"""Fail-closed validation for trusted-bootstrap-repair:v1.

This module validates a narrowly-scoped proposal. It does not execute target
code, write files, change rulesets, or grant bypass permissions.
"""
from __future__ import annotations
from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any, Mapping

MARKER = "trusted-bootstrap-repair:v1"
MAX_BODY_BYTES = 16_384
MAX_CHANGES = 8
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$")
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
REPAIR_PROFILES: dict[str, tuple[str, frozenset[str]]] = {
    "compare-api-head-sha-v1": (
        "mojtaba-arvin/resilient-delivery",
        frozenset({"scripts/check_commit_identity.py"}),
    ),
    "bootstrap-protected-self-test-v1": (
        "mojtaba-arvin/github-repository-bootstrap",
        frozenset({"tests/fixtures/trusted-bootstrap-repair-test.txt"}),
    ),
}

class TrustedBootstrapRepairError(ValueError):
    """Invalid or untrusted repair request."""

@dataclass(frozen=True)
class RepairChange:
    path: str
    expected_current_sha256: str
    proposed_sha256: str

@dataclass(frozen=True)
class TrustedBootstrapRepair:
    request_id: str
    repository: str
    default_branch: str
    base_sha: str
    head_sha: str
    profile: str
    actor_id: int
    actor_login: str
    installation_id: int
    source_issue_number: int
    changes: tuple[RepairChange, ...]

def _strict_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise TrustedBootstrapRepairError(f"duplicate JSON key: {key}")
        result[key] = value
    return result

def _exact_keys(value: Any, required: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != required:
        raise TrustedBootstrapRepairError(f"{label} must contain exactly: {', '.join(sorted(required))}")
    return value

def _positive_int(value: Any, label: str) -> int:
    if type(value) is not int or value <= 0:
        raise TrustedBootstrapRepairError(f"{label} must be a positive integer")
    return value

def parse_trusted_bootstrap_repair(body: str) -> TrustedBootstrapRepair:
    if not isinstance(body, str) or len(body.encode("utf-8")) > MAX_BODY_BYTES:
        raise TrustedBootstrapRepairError("request body must be UTF-8 text within the size limit")
    lines = body.splitlines()
    if not lines or lines[0].strip() != MARKER:
        raise TrustedBootstrapRepairError(f"missing exact {MARKER} marker")
    try:
        payload = json.loads("\n".join(lines[1:]), object_pairs_hook=_strict_object)
    except (json.JSONDecodeError, TypeError) as exc:
        raise TrustedBootstrapRepairError("request payload must be valid JSON without duplicate keys") from exc
    root = _exact_keys(payload, {
        "schema_version", "request_id", "repository", "default_branch", "base_sha",
        "head_sha", "profile", "actor", "installation_id", "source_issue_number", "changes"
    }, "request")
    if type(root["schema_version"]) is not int or root["schema_version"] != 1:
        raise TrustedBootstrapRepairError("unsupported schema_version")
    request_id, repository, branch = root["request_id"], root["repository"], root["default_branch"]
    base_sha, head_sha, profile = root["base_sha"], root["head_sha"], root["profile"]
    if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
        raise TrustedBootstrapRepairError("invalid request_id")
    if not isinstance(repository, str) or not REPOSITORY_RE.fullmatch(repository):
        raise TrustedBootstrapRepairError("invalid repository")
    if not isinstance(branch, str) or not re.fullmatch(r"[A-Za-z0-9._/-]{1,200}", branch) or branch.startswith("/") or ".." in branch.split("/"):
        raise TrustedBootstrapRepairError("invalid default_branch")
    if not isinstance(base_sha, str) or not SHA40_RE.fullmatch(base_sha):
        raise TrustedBootstrapRepairError("base_sha must be a full lowercase commit SHA")
    if not isinstance(head_sha, str) or not SHA40_RE.fullmatch(head_sha) or base_sha == head_sha:
        raise TrustedBootstrapRepairError("head_sha must be a distinct full lowercase commit SHA")
    if not isinstance(profile, str) or profile not in REPAIR_PROFILES:
        raise TrustedBootstrapRepairError("unsupported repair profile")
    expected_repository, allowed_paths = REPAIR_PROFILES[profile]
    if repository != expected_repository:
        raise TrustedBootstrapRepairError("repository is not authorized for this repair profile")
    actor = _exact_keys(root["actor"], {"id", "login"}, "actor")
    actor_id = _positive_int(actor["id"], "actor.id")
    actor_login = actor["login"]
    if not isinstance(actor_login, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,39}", actor_login):
        raise TrustedBootstrapRepairError("invalid actor.login")
    installation_id = _positive_int(root["installation_id"], "installation_id")
    source_issue_number = _positive_int(root["source_issue_number"], "source_issue_number")
    raw_changes = root["changes"]
    if not isinstance(raw_changes, list) or len(raw_changes) != len(allowed_paths):
        raise TrustedBootstrapRepairError("changes must contain the complete exact repair profile path set")
    changes, seen = [], set()
    for raw in raw_changes:
        item = _exact_keys(raw, {"path", "expected_current_sha256", "proposed_sha256"}, "change")
        path, before, after = item["path"], item["expected_current_sha256"], item["proposed_sha256"]
        if not isinstance(path, str) or path not in allowed_paths:
            raise TrustedBootstrapRepairError("change path is outside the code-owned repair profile")
        if path in seen:
            raise TrustedBootstrapRepairError("duplicate change path")
        seen.add(path)
        if not isinstance(before, str) or not SHA256_RE.fullmatch(before):
            raise TrustedBootstrapRepairError("expected_current_sha256 must be lowercase SHA-256")
        if not isinstance(after, str) or not SHA256_RE.fullmatch(after) or before == after:
            raise TrustedBootstrapRepairError("proposed_sha256 must be a distinct lowercase SHA-256")
        changes.append(RepairChange(path, before, after))
    if seen != set(allowed_paths):
        raise TrustedBootstrapRepairError("repair profile requires its complete exact path set")
    return TrustedBootstrapRepair(
        request_id, repository, branch, base_sha, head_sha, profile, actor_id,
        actor_login, installation_id, source_issue_number, tuple(changes)
    )

def validate_trusted_bootstrap_repair(
    request: TrustedBootstrapRepair, *, authenticated_actor_id: int,
    authenticated_actor_login: str, authenticated_installation_id: int,
    actual_repository: str, actual_default_branch: str, actual_base_sha: str,
    actual_head_sha: str, current_file_sha256: Mapping[str, str],
    proposed_file_sha256: Mapping[str, str],
) -> str:
    """Bind proposal to independently observed actor, installation, refs and bytes."""
    if request.actor_id != authenticated_actor_id or request.actor_login != authenticated_actor_login:
        raise TrustedBootstrapRepairError("request actor does not match authenticated event actor")
    if request.installation_id != authenticated_installation_id:
        raise TrustedBootstrapRepairError("request installation does not match authenticated App installation")
    if request.repository != actual_repository or request.default_branch != actual_default_branch:
        raise TrustedBootstrapRepairError("target repository or default branch changed")
    if request.base_sha != actual_base_sha or request.head_sha != actual_head_sha:
        raise TrustedBootstrapRepairError("base or head SHA changed; refusing stale repair")
    for change in request.changes:
        if current_file_sha256.get(change.path) != change.expected_current_sha256:
            raise TrustedBootstrapRepairError(f"current file digest mismatch: {change.path}")
        if proposed_file_sha256.get(change.path) != change.proposed_sha256:
            raise TrustedBootstrapRepairError(f"proposed file digest mismatch: {change.path}")
    canonical = {
        "schema_version": 1, "request_id": request.request_id,
        "repository": request.repository, "default_branch": request.default_branch,
        "base_sha": request.base_sha, "head_sha": request.head_sha,
        "profile": request.profile, "actor": {"id": request.actor_id, "login": request.actor_login},
        "installation_id": request.installation_id, "source_issue_number": request.source_issue_number,
        "changes": [{"path": c.path, "expected_current_sha256": c.expected_current_sha256, "proposed_sha256": c.proposed_sha256} for c in request.changes],
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
