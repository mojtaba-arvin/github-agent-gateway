"""Pinned, target-scoped branch-name policy compatibility.

The adapter intentionally mirrors only the new-branch patterns from the
consumer validator. Reserved and legacy refs are not accepted for creation.
Every match is bound to the exact Git blob of the consumer's validator and is
re-verified against the live default branch before preview and mutation.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

GITHUB_API = "https://api.github.com"
GITHUB_API_VERSION = "2022-11-28"


class BranchPolicyError(ValueError):
    """Raised when a pinned target branch policy cannot be established."""


@dataclass(frozen=True)
class BranchRule:
    rule_id: str
    pattern: str

    @property
    def compiled(self) -> re.Pattern[str]:
        return re.compile(self.pattern)


@dataclass(frozen=True)
class TargetBranchPolicy:
    repository: str
    source_path: str
    source_blob_sha: str
    policy_version: str
    rules: tuple[BranchRule, ...]


AI_SERVICE_MARKETPLACE_POLICY = TargetBranchPolicy(
    repository="mojtaba-arvin/ai-service-marketplace",
    source_path="scripts/validate_branch_name.py",
    source_blob_sha="1c491eef3a34d8d7d9fc764909cfd3bbf7531bac",
    policy_version="blob:1c491eef3a34d8d7d9fc764909cfd3bbf7531bac",
    rules=(
        BranchRule("issue-execution", r"^work/issue-[1-9][0-9]*-execution$"),
        BranchRule("issue-recovery", r"^work/issue-[1-9][0-9]*-recovery-[1-9][0-9]*$"),
        BranchRule("documentation-acceptance", r"^docs/issue-[1-9][0-9]*-acceptance$"),
        BranchRule(
            "generated-bootstrap-update",
            r"^chore/issue-[1-9][0-9]*-(?:bootstrap-update|template-update)-[0-9a-f]{12}$",
        ),
        BranchRule(
            "generated-bootstrap-adoption",
            r"^feat/issue-[1-9][0-9]*-bootstrap-adoption-[0-9a-f]{12}$",
        ),
    ),
)

TARGET_BRANCH_POLICIES = {
    AI_SERVICE_MARKETPLACE_POLICY.repository.casefold(): AI_SERVICE_MARKETPLACE_POLICY,
}


def target_branch_policy_for_repository(repository: str) -> TargetBranchPolicy | None:
    if not isinstance(repository, str):
        return None
    return TARGET_BRANCH_POLICIES.get(repository.casefold())


def is_target_branch_policy_repository(repository: str) -> bool:
    return target_branch_policy_for_repository(repository) is not None


def match_target_branch_policy(
    repository: str,
    branch_name: str,
    expected_policy_blob_sha: Any,
) -> dict[str, str]:
    policy = target_branch_policy_for_repository(repository)
    if policy is None:
        raise BranchPolicyError("no target-specific branch policy is registered for this repository")
    if expected_policy_blob_sha != policy.source_blob_sha:
        raise BranchPolicyError(
            "expected_policy_blob_sha must pin the registered consumer validator source"
        )
    if not isinstance(branch_name, str) or not branch_name:
        raise BranchPolicyError("target branch name must be a non-empty string")
    matches = [rule for rule in policy.rules if rule.compiled.fullmatch(branch_name)]
    if len(matches) != 1:
        raise BranchPolicyError(
            "branch name does not match exactly one supported new-branch rule in the pinned target policy"
        )
    rule = matches[0]
    return {
        "repository": policy.repository,
        "branch_name": branch_name,
        "source_path": policy.source_path,
        "source_blob_sha": policy.source_blob_sha,
        "policy_version": policy.policy_version,
        "matched_rule_id": rule.rule_id,
        "matched_pattern": rule.pattern,
    }


def github_api_json(path: str, *, token: str | None = None) -> dict[str, Any]:
    """Read one bounded GitHub REST JSON resource; never follows caller URLs."""
    if not isinstance(path, str) or not path.startswith("/repos/") or "://" in path:
        raise BranchPolicyError("branch policy source lookup path is invalid")
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
        "User-Agent": "github-agent-gateway-branch-policy",
    }
    if token:
        if not isinstance(token, str) or "\n" in token or "\r" in token:
            raise BranchPolicyError("branch policy source lookup credential is invalid")
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(GITHUB_API + path, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            raw = response.read(1_000_001)
            if len(raw) > 1_000_000:
                raise BranchPolicyError("branch policy source response exceeds the bounded size")
            payload = json.loads(raw.decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BranchPolicyError("pinned target branch policy source could not be fetched") from exc
    if not isinstance(payload, dict):
        raise BranchPolicyError("pinned target branch policy source response is incomplete")
    return payload


def verify_target_branch_policy_source(
    repository: str,
    branch_name: str,
    expected_policy_blob_sha: Any,
    *,
    request_json: Callable[[str], dict[str, Any]],
) -> dict[str, Any]:
    """Verify the live target source and return auditable exact-rule evidence."""
    evidence = match_target_branch_policy(repository, branch_name, expected_policy_blob_sha)
    policy = target_branch_policy_for_repository(repository)
    assert policy is not None

    try:
        repository_data = request_json(f"/repos/{policy.repository}")
        if (
            not isinstance(repository_data, dict)
            or not isinstance(repository_data.get("full_name"), str)
            or repository_data["full_name"].casefold() != policy.repository.casefold()
            or repository_data.get("private") is not False
        ):
            raise BranchPolicyError("target repository identity or public visibility could not be established")
        default_branch = repository_data.get("default_branch")
        if not isinstance(default_branch, str) or not default_branch or len(default_branch) > 255:
            raise BranchPolicyError("target repository default branch could not be established")
        ref = urllib.parse.quote(default_branch, safe="")
        source_path = urllib.parse.quote(policy.source_path, safe="/")
        source_data = request_json(
            f"/repos/{policy.repository}/contents/{source_path}?ref={ref}"
        )
        if (
            not isinstance(source_data, dict)
            or source_data.get("type") != "file"
            or source_data.get("encoding") != "base64"
            or source_data.get("sha") != policy.source_blob_sha
            or not isinstance(source_data.get("content"), str)
        ):
            raise BranchPolicyError("live target validator source does not match the pinned blob")
        source_bytes = base64.b64decode(source_data["content"], validate=False)
        source_text = source_bytes.decode("utf-8")
        git_blob = b"blob " + str(len(source_bytes)).encode("ascii") + b"\0" + source_bytes
        observed_blob_sha = hashlib.sha1(git_blob, usedforsecurity=False).hexdigest()
        if observed_blob_sha != policy.source_blob_sha or not source_text.strip():
            raise BranchPolicyError("live target validator content failed exact Git blob verification")
    except BranchPolicyError:
        raise
    except Exception as exc:
        raise BranchPolicyError("pinned target branch policy source could not be established") from exc

    return {
        **evidence,
        "source_ref": default_branch,
        "verified": True,
    }
