"""Gateway-owned execution adapter for the Bootstrap schema-v2 Template Update API."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

from .api_contract import (
    BOOTSTRAP_SOURCE_REPOSITORY,
    BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS,
    BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS,
    BOOTSTRAP_TEMPLATE_UPDATE_THREE_VALUE_SOURCE_COMMITS,
)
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

# These paths describe branch policy for humans and agents; they do not enforce
# branch names. A customized destination copy must not invalidate an otherwise
# byte-identical pinned validator, loader, and enforcement workflow/hook.
INFORMATIONAL_BRANCH_POLICY_PATHS = frozenset({
    "docs/branch-naming-policy.md",
    ".agents/skills/branch-naming/SKILL.md",
    "docs/governance/branch-naming.md",
    "docs/governance/branch-naming-policy.md",
    "docs/governance/branch-and-commit-policy.md",
})


def _install_informational_branch_policy_overlay(template_update_module: Any) -> bool:
    """Ignore only informational docs when resolving the pinned default policy.

    The full destination tree is still supplied to plan generation, so local
    documentation is preserved. Existing destination attestations are validated
    by the pinned Bootstrap source unchanged; executable validators, loaders,
    enforcement workflows/hooks, and unknown policy markers remain fail-closed.
    """
    original = getattr(template_update_module, "load_destination_branch_policy", None)
    if not callable(original) or getattr(original, "_gateway_informational_overlay", False):
        return False

    def load_destination_branch_policy(repository, entries, cache, *args, **kwargs):
        if not isinstance(entries, dict):
            return original(repository, entries, cache, *args, **kwargs)
        if "branch-policy.json" in entries or ".github/branch-policy.json" in entries:
            return original(repository, entries, cache, *args, **kwargs)
        source_entries = kwargs.get("source_entries")
        if not isinstance(source_entries, dict):
            return original(repository, entries, cache, *args, **kwargs)
        filtered_entries = entries
        for path in INFORMATIONAL_BRANCH_POLICY_PATHS:
            actual = entries.get(path)
            expected = source_entries.get(path)
            if (
                isinstance(actual, dict)
                and isinstance(expected, dict)
                and actual.get("sha256")
                and expected.get("sha256")
                and actual["sha256"] != expected["sha256"]
            ):
                if filtered_entries is entries:
                    filtered_entries = dict(entries)
                filtered_entries.pop(path, None)
        return original(repository, filtered_entries, cache, *args, **kwargs)

    load_destination_branch_policy._gateway_informational_overlay = True
    load_destination_branch_policy.__wrapped__ = original
    template_update_module.load_destination_branch_policy = load_destination_branch_policy
    return True


def _reconcile_existing_pr_apply(
    repository: str,
    plan: dict[str, Any],
    existing_pr_context: dict[str, Any],
    default_branch: str,
    destination_base_sha: str,
    plan_digest: str,
    idempotency_key: str,
) -> dict[str, Any]:
    """Read back one already-attempted existing-PR Apply; never replay or write."""
    try:
        import template_update as bootstrap_template_update
    except Exception as exc:
        return {"verified": False, "reason": "RECONCILIATION_SOURCE_UNAVAILABLE", "error": str(exc)}

    binding = plan.get("existing_pr")
    if not isinstance(binding, dict) or any(
        binding.get(key) != existing_pr_context.get(key)
        for key in ("pull_request_number", "tracking_issue_number", "head_branch", "head_sha")
    ):
        return {
            "verified": False,
            "reason": "EXISTING_PR_BINDING_UNAVAILABLE",
            "expected": {"existing_pr": existing_pr_context},
            "observed": {"existing_pr": binding},
        }
    base_is_ancestor = binding.get("base_is_ancestor")
    if type(base_is_ancestor) is not bool:
        return {
            "verified": False,
            "reason": "EXPECTED_PARENTAGE_UNAVAILABLE",
            "expected": {"base_is_ancestor": "boolean"},
            "observed": {"base_is_ancestor": base_is_ancestor},
        }

    pull_number = existing_pr_context["pull_request_number"]
    issue_number = existing_pr_context["tracking_issue_number"]
    branch = existing_pr_context["head_branch"]
    original_head = existing_pr_context["head_sha"]
    expected_parents = [original_head] if base_is_ancestor else [original_head, destination_base_sha]
    marker = (
        f"Bootstrap-Existing-PR-Update: {pull_number}:{issue_number}:"
        f"{original_head}:{destination_base_sha}:{plan_digest}:{idempotency_key}"
    )

    expected_tree: dict[str, dict[str, str] | None] = {}
    operations = plan.get("operations")
    pr_delta = binding.get("pr_delta")
    if not isinstance(operations, list) or not isinstance(pr_delta, list):
        return {"verified": False, "reason": "EXPECTED_TREE_UNAVAILABLE"}
    for item in operations:
        if not isinstance(item, dict):
            return {"verified": False, "reason": "EXPECTED_TREE_INVALID"}
        path = item.get("path")
        digest = item.get("sha256")
        mode = item.get("mode")
        if (
            not isinstance(path, str) or not path or not isinstance(digest, str)
            or not DIGEST_RE.fullmatch(digest) or mode not in {"100644", "100755"}
        ):
            return {"verified": False, "reason": "EXPECTED_TREE_INVALID", "path": path}
        expected_tree[path] = {"sha256": digest, "mode": mode}
    for item in pr_delta:
        if not isinstance(item, dict):
            return {"verified": False, "reason": "EXPECTED_PR_DELTA_INVALID"}
        path = item.get("path")
        if not isinstance(path, str) or not path:
            return {"verified": False, "reason": "EXPECTED_PR_DELTA_INVALID"}
        digest = item.get("sha256")
        mode = item.get("mode")
        if item.get("action") == "delete" or digest is None:
            expected_tree[path] = None
        elif (
            isinstance(digest, str) and DIGEST_RE.fullmatch(digest)
            and mode in {"100644", "100755"}
        ):
            expected_tree[path] = {"sha256": digest, "mode": mode}
        else:
            return {"verified": False, "reason": "EXPECTED_PR_DELTA_INVALID", "path": path}

    # The existing PR delta describes the old branch tree. For paths that
    # the current Preview plans to write, its exact planned digest is newer
    # and authoritative; otherwise a stale delta can mask the current
    # manifest bytes and cause a false TREE_DIGEST_MISMATCH.
    manifest_update = plan.get("manifest_update")
    if isinstance(manifest_update, dict):
        manifest_path = manifest_update.get("path")
        manifest_digest = manifest_update.get("sha256")
        if (
            manifest_path != "bootstrap-manifest.json"
            or not isinstance(manifest_digest, str)
            or not DIGEST_RE.fullmatch(manifest_digest)
        ):
            return {"verified": False, "reason": "EXPECTED_MANIFEST_UPDATE_INVALID"}
        prior_manifest = expected_tree.get(manifest_path)
        if prior_manifest is None:
            if manifest_update.get("changed") is True:
                return {
                    "verified": False,
                    "reason": "EXPECTED_MANIFEST_TREE_ENTRY_UNAVAILABLE",
                    "path": manifest_path,
                }
        else:
            mode = prior_manifest.get("mode") if isinstance(prior_manifest, dict) else None
            if mode not in {"100644", "100755"}:
                return {
                    "verified": False,
                    "reason": "EXPECTED_MANIFEST_MODE_UNAVAILABLE",
                    "path": manifest_path,
                }
            expected_tree[manifest_path] = {"sha256": manifest_digest, "mode": mode}

    if not expected_tree or len(expected_tree) > 300:
        return {
            "verified": False,
            "reason": "EXPECTED_TREE_OUT_OF_BOUNDS",
            "expected_path_count": len(expected_tree),
        }

    expected = {
        "pull_request_number": pull_number,
        "tracking_issue_number": issue_number,
        "head_branch": branch,
        "original_head_sha": original_head,
        "base_branch": binding.get("base_branch", default_branch),
        "destination_base_sha": destination_base_sha,
        "plan_digest": plan_digest,
        "idempotency_key": idempotency_key,
        "commit_marker": marker,
        "parent_shas": expected_parents,
        "tree_paths": sorted(expected_tree),
    }
    observed: dict[str, Any] = {}
    last_error = None
    delays = (0.25, 0.5, 1.0, 2.0)
    for attempt in range(5):
        observed = {"attempt": attempt + 1}
        try:
            base_ref = bootstrap_template_update.graphql_ref(
                repository, f"refs/heads/{binding.get('base_branch', default_branch)}"
            )
            observed["destination_base_sha"] = ((base_ref or {}).get("target") or {}).get("oid")
            if observed["destination_base_sha"] != destination_base_sha:
                return {
                    "verified": False, "reason": "DESTINATION_BASE_CHANGED",
                    "expected": expected, "observed": observed,
                }
            ref = bootstrap_template_update.graphql_ref(repository, f"refs/heads/{branch}")
            branch_sha = ((ref or {}).get("target") or {}).get("oid")
            observed["branch_ref_sha"] = branch_sha
            if not isinstance(branch_sha, str) or not SHA_RE.fullmatch(branch_sha) or branch_sha == original_head:
                last_error = "BRANCH_REF_NOT_UPDATED"
                if attempt < len(delays):
                    time.sleep(delays[attempt])
                continue

            commit = bootstrap_template_update.graphql_commit(repository, branch_sha)
            commit_message = commit.get("message") or ""
            parents = [
                parent.get("oid")
                for parent in (commit.get("parents") or {}).get("nodes", [])
                if isinstance(parent, dict)
            ]
            observed["commit_parents"] = parents
            observed["commit_marker_present"] = marker in commit_message
            if marker not in commit_message:
                return {"verified": False, "reason": "COMMIT_MARKER_MISMATCH", "expected": expected, "observed": observed}
            if parents != expected_parents:
                return {"verified": False, "reason": "COMMIT_PARENTAGE_MISMATCH", "expected": expected, "observed": observed}

            pull = bootstrap_template_update.graphql_pull(repository, pull_number)
            issue = bootstrap_template_update.graphql_issue(repository, issue_number)
            observed.update({
                "pull_request_state": pull.get("state"),
                "pull_request_head_branch": pull.get("headRefName"),
                "pull_request_head_sha": pull.get("headRefOid"),
                "pull_request_base_branch": pull.get("baseRefName"),
                "pull_request_url": pull.get("url"),
                "tracking_issue_state": issue.get("state"),
            })
            if (
                pull.get("state") != "OPEN"
                or pull.get("headRefName") != branch
                or pull.get("baseRefName") != binding.get("base_branch", default_branch)
                or pull.get("headRefOid") != branch_sha
                or (pull.get("headRepository") or {}).get("nameWithOwner") != repository
                or (pull.get("baseRepository") or {}).get("nameWithOwner") != repository
                or not re.search(rf"(?i)\bcloses\s+#{issue_number}\b", pull.get("body") or "")
                or issue.get("state") != "OPEN"
                or "Machine correlation marker:" not in (issue.get("body") or "")
            ):
                last_error = "PULL_REQUEST_READBACK_NOT_CONVERGED"
                if attempt < len(delays):
                    time.sleep(delays[attempt])
                continue

            _tree_sha, entries = bootstrap_template_update.tree_map(
                repository, branch_sha, set(expected_tree)
            )
            cache: dict[str, bytes] = {}
            for path, expected_entry in expected_tree.items():
                entry = entries.get(path)
                if expected_entry is None:
                    if entry is not None:
                        return {
                            "verified": False, "reason": "TREE_DELETE_READBACK_MISMATCH",
                            "expected": expected, "observed": {**observed, "path": path},
                        }
                    continue
                if (
                    not isinstance(entry, dict)
                    or entry.get("type") != "blob"
                    or entry.get("mode") != expected_entry["mode"]
                ):
                    return {
                        "verified": False, "reason": "TREE_MODE_OR_TYPE_MISMATCH",
                        "expected": expected, "observed": {**observed, "path": path, "entry": entry},
                    }
                blob = bootstrap_template_update.decode_blob(repository, entry, cache)
                actual_digest = bootstrap_template_update.sha256(blob, path)
                if actual_digest != expected_entry["sha256"]:
                    return {
                        "verified": False, "reason": "TREE_DIGEST_MISMATCH",
                        "expected": expected, "observed": {
                            **observed, "path": path,
                            "expected_sha256": expected_entry["sha256"],
                            "actual_sha256": actual_digest,
                        },
                    }
            return {
                "verified": True,
                "pull_request_number": pull_number,
                "pull_request_url": pull.get("url"),
                "head_sha": branch_sha,
                "parent_shas": parents,
                "verified_paths": sorted(expected_tree),
                "attempts": attempt + 1,
                "expected": expected,
                "observed": observed,
            }
        except Exception as exc:
            last_error = str(exc)
            observed["read_error"] = last_error
            if attempt < len(delays):
                time.sleep(delays[attempt])

    return {
        "verified": False,
        "reason": "READ_AFTER_WRITE_NOT_CONVERGED",
        "last_error": last_error,
        "expected": expected,
        "observed": observed,
    }


def _compact_plan(preview: dict[str, Any]) -> dict[str, Any]:
    plan = preview.get("plan") if isinstance(preview.get("plan"), dict) else {}
    # Keep the caller's apply bindings at the front of the serialized plan.
    # The Issue Inbox comment can be truncated, so these values must precede
    # optional file arrays and detailed preview evidence.
    plan_digest = preview.get("plan_digest") or plan.get("plan_id") or plan.get("composite_plan_digest")
    destination_base_sha = preview.get("destination_base_sha") or plan.get("destination_base_sha")
    idempotency_key = preview.get("idempotency_key") or plan.get("idempotency_key")
    compact: dict[str, Any] = {}
    if isinstance(plan_digest, str) and DIGEST_RE.fullmatch(plan_digest):
        compact["plan_digest"] = plan_digest
    if isinstance(destination_base_sha, str) and SHA_RE.fullmatch(destination_base_sha):
        compact["destination_base_sha"] = destination_base_sha
    if isinstance(idempotency_key, str) and re.fullmatch(r"template-update-v1:[0-9a-f]{64}", idempotency_key):
        compact["idempotency_key"] = idempotency_key

    keys = (
        "default_branch", "destination_base_sha", "summary", "conflicts",
        "manifest_update", "gateway_child_validation", "existing_pr",
    )
    compact.update({key: plan[key] for key in keys if key in plan})
    compact.update(_compact_preview(plan))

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


def _call_with_template_update_source_compat(
    callback: Any,
    *args: Any,
    compat_source_commit: str | None = None,
    **kwargs: Any,
) -> Any:
    """Preserve the source-revision-specific Template Update tuple contract.

    Current approved consumers destructure all three values. Older approved
    consumers destructure only the Gateway identity and capability bases, so
    only those historical revisions receive the two-value compatibility view.
    compat_source_commit is adapter-only metadata and is never forwarded to the Bootstrap callback.
    """
    source_commit = compat_source_commit or kwargs.get("source_commit")
    if source_commit in BOOTSTRAP_TEMPLATE_UPDATE_THREE_VALUE_SOURCE_COMMITS:
        return callback(*args, **kwargs)

    import adoption

    loader = getattr(adoption, "load_gateway_source_contract", None)
    if not callable(loader):
        return callback(*args, **kwargs)

    def compatible_loader(*loader_args: Any, **loader_kwargs: Any) -> Any:
        result = loader(*loader_args, **loader_kwargs)
        if isinstance(result, tuple) and len(result) == 3:
            return result[0], result[1]
        return result

    adoption.load_gateway_source_contract = compatible_loader
    try:
        return callback(*args, **kwargs)
    finally:
        adoption.load_gateway_source_contract = loader


def _reconcile_prewrite_apply_failure(
    repository: str,
    default_branch: str,
    destination_base_sha: str,
    client: Any,
) -> dict[str, Any] | None:
    """Prove an Apply exception occurred before any target mutation was attempted."""
    evidence = getattr(client, "mutation_evidence", None)
    if (
        not isinstance(evidence, list)
        or evidence
        or not isinstance(default_branch, str)
        or not default_branch
        or not isinstance(destination_base_sha, str)
        or not SHA_RE.fullmatch(destination_base_sha)
    ):
        return None
    try:
        import template_update as bootstrap_template_update
        observed_ref = bootstrap_template_update.graphql_ref(
            repository, f"refs/heads/{default_branch}"
        )
        observed_sha = ((observed_ref or {}).get("target") or {}).get("oid")
    except Exception:
        return None
    if observed_sha != destination_base_sha:
        return None
    evidence_document = {
        "repository": repository,
        "default_branch": default_branch,
        "expected_default_branch_sha": destination_base_sha,
        "observed_default_branch_sha": observed_sha,
        "target_mutation_evidence": [],
        "readback_count": 1,
    }
    evidence_sha256 = hashlib.sha256(
        json.dumps(evidence_document, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "verified": True,
        "verifier_id": "gh021-no-target-mutation-v1",
        "reason": "NO_TARGET_MUTATION_ATTEMPTED",
        "read_only": True,
        "no_reachable_change": True,
        "automatic_replay_allowed": False,
        "retry_authorized": True,
        "reachable_mutations": 0,
        "readback_count": 1,
        "evidence_sha256": evidence_sha256,
        "target_state_sha256": hashlib.sha256(
            f"{repository}:{default_branch}:{observed_sha}".encode("utf-8")
        ).hexdigest(),
        "repository": repository,
        "default_branch": default_branch,
        "expected_default_branch_sha": destination_base_sha,
        "observed_default_branch_sha": observed_sha,
        "default_branch_unchanged": True,
        "target_mutation_evidence": [],
    }


def _reconcile_blob_only_apply_failure(
    repository: str,
    default_branch: str,
    destination_base_sha: str,
    client: Any,
) -> dict[str, Any] | None:
    """Prove a failed new adoption left only unreachable Git blob objects.

    This is read-only. It deliberately refuses to classify incomplete,
    ambiguous, non-blob, or non-accepted mutation evidence as safe.
    """
    evidence = getattr(client, "mutation_evidence", None)
    if (
        not isinstance(evidence, list)
        or not evidence
        or len(evidence) >= 64
        or not isinstance(default_branch, str)
        or not default_branch
        or not isinstance(destination_base_sha, str)
        or not SHA_RE.fullmatch(destination_base_sha)
    ):
        return None
    for item in evidence:
        if not isinstance(item, dict):
            return None
        path = str(item.get("path") or "").rstrip("/")
        status = item.get("http_status")
        if (
            item.get("method") != "POST"
            or not path.endswith("/git/blobs")
            or item.get("accepted") is not True
            or item.get("outcome") != "accepted"
            or not isinstance(status, int)
            or not 200 <= status < 300
            or not isinstance(item.get("request_sha256"), str)
            or not DIGEST_RE.fullmatch(item["request_sha256"])
            or not isinstance(item.get("response_sha256"), str)
            or not DIGEST_RE.fullmatch(item["response_sha256"])
            or item.get("additional_mutations_omitted")
        ):
            return None
    try:
        import template_update as bootstrap_template_update
        observed_ref = bootstrap_template_update.graphql_ref(
            repository, f"refs/heads/{default_branch}"
        )
        observed_sha = ((observed_ref or {}).get("target") or {}).get("oid")
    except Exception:
        return None
    if observed_sha != destination_base_sha:
        return None
    return {
        "verified": True,
        "reason": "NO_REACHABLE_REPOSITORY_CHANGE",
        "read_only": True,
        "no_reachable_change": True,
        "automatic_replay_allowed": False,
        "repository": repository,
        "default_branch": default_branch,
        "expected_default_branch_sha": destination_base_sha,
        "observed_default_branch_sha": observed_sha,
        "default_branch_unchanged": True,
        "accepted_unreferenced_blob_writes": len(evidence),
        "non_blob_mutation_count": 0,
        "evidence_complete": True,
    }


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
    allowed_source_commits = BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS
    if mode == "template_update_preview":
        allowed_source_commits = (
            BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS | BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS
        )
    if source_commit not in allowed_source_commits:
        raise TaskError("request does not match the Gateway-approved immutable Template Update source revision for this mode")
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
        import template_update as bootstrap_template_update
        _install_informational_branch_policy_overlay(bootstrap_template_update)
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
            preview = _call_with_template_update_source_compat(
                preview_template_update,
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
                error_codes = preview.get("error_codes")
                error_code = preview.get("error_code")
                if not isinstance(error_code, str) or not re.fullmatch(r"[A-Z0-9_]{2,80}", error_code):
                    error_code = next(
                        (item for item in error_codes
                         if isinstance(item, str) and re.fullmatch(r"[A-Z0-9_]{2,80}", item)),
                        None,
                    ) if isinstance(error_codes, list) else None

                # Conflict details are intentionally reduced to reason-code counts.
                # Never copy destination paths, repository identities, or raw payloads
                # into the installation-wide rollout diagnostic.
                conflict_reasons: dict[str, int] = {}
                conflicts = preview.get("conflicts")
                if isinstance(conflicts, list):
                    for conflict in conflicts[:200]:
                        reason = conflict.get("reason") if isinstance(conflict, dict) else None
                        if isinstance(reason, str) and re.fullmatch(r"[A-Z0-9_]{2,80}", reason):
                            conflict_reasons[reason] = conflict_reasons.get(reason, 0) + 1
                if error_code is None and conflict_reasons:
                    error_code = (
                        next(iter(conflict_reasons))
                        if len(conflict_reasons) == 1
                        else "DESTINATION_CONFLICTS"
                    )
                summary = preview.get("summary")
                if not isinstance(summary, str) or not summary.strip():
                    summary = ""
                summary = " ".join(summary.split())[:180]
                if conflict_reasons:
                    reason_summary = ", ".join(
                        f"{reason}={count}" for reason, count in sorted(conflict_reasons.items())
                    )[:140]
                    summary = f"Destination conflicts: {reason_summary}"
                return _result("bootstrap.adoption", "error", {
                    "adoption_status": preview.get("status", "PREVIEW_FAILED"),
                    "error_code": error_code,
                    "summary": summary or None,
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
                applied = _call_with_template_update_source_compat(
                    apply_template_update,
                    preview,
                    idempotency_key=idempotency_key,
                    source_root=root,
                    github_api_client=client,
                    gateway_child_result=child_result,
                    commit_identity=commit_identity,
                    compat_source_commit=source_commit,
                )
            except Exception as exc:
                failure = _adapter_error(exc, "template_update_apply")
                reconciliation = None
                if existing_pr_context is not None:
                    reconciliation = _reconcile_existing_pr_apply(
                        request.repository, plan, existing_pr_context, default_branch,
                        destination_base_sha, plan_digest, idempotency_key,
                    )
                    if reconciliation.get("verified") is True:
                        return _result("bootstrap.adoption", "ok", {
                            "adoption_status": "EXISTING_PR_UPDATED",
                            "template_update_mode": "apply",
                            "repository": request.repository,
                            "source_repository": BOOTSTRAP_SOURCE_REPOSITORY,
                            "source_commit": source_commit,
                            "destination_base_sha": destination_base_sha,
                            "plan_digest": plan_digest,
                            "idempotency_key": idempotency_key,
                            "pull_request_number": reconciliation["pull_request_number"],
                            "pull_request_url": reconciliation["pull_request_url"],
                            "head_sha": reconciliation["head_sha"],
                            "parent_shas": reconciliation["parent_shas"],
                            "verified_paths": reconciliation["verified_paths"],
                            "read_back_verified": True,
                            "reconciled_after_write": True,
                            "reconciliation_attempts": reconciliation["attempts"],
                            "reconciliation": reconciliation,
                            "no_writes": False,
                            "writes_performed": True,
                            "apply_result": {"status": "EXISTING_PR_UPDATED", "reconciled": True},
                            "initial_readback_error": {
                                "error_category": failure.category,
                                "error_code": failure.error_code,
                                "stage": failure.stage,
                                "summary": failure.summary,
                            },
                        })
                if existing_pr_context is None:
                    reconciliation = _reconcile_prewrite_apply_failure(
                        request.repository, default_branch, destination_base_sha, client,
                    )
                    if reconciliation and reconciliation.get("verified") is True:
                        return _result("bootstrap.adoption", "error", {
                            "adoption_status": "FAILED_NO_TARGET_MUTATION",
                            "error_category": failure.category,
                            "error_code": "BOOTSTRAP_APPLY_NO_TARGET_MUTATION",
                            "root_error_code": failure.error_code,
                            "stage": failure.stage,
                            "summary": (
                                "Bootstrap Apply failed before any target mutation was attempted; "
                                "the empty target mutation journal and exact default-branch read-back "
                                "prove that no target change occurred. One explicit predecessor-bound retry is authorized."
                            ),
                            "repository": request.repository,
                            "source_commit": source_commit,
                            "destination_base_sha": destination_base_sha,
                            "plan_digest": plan_digest,
                            "idempotency_key": idempotency_key,
                            "reconciliation_required": False,
                            "reconciliation": reconciliation,
                            "no_writes": True,
                            "writes_performed": False,
                            "retry_authorized": True,
                        })
                    reconciliation = _reconcile_blob_only_apply_failure(
                        request.repository, default_branch, destination_base_sha, client,
                    )
                    if reconciliation and reconciliation.get("verified") is True:
                        return _result("bootstrap.adoption", "error", {
                            "adoption_status": "FAILED_NO_REACHABLE_CHANGE",
                            "error_category": failure.category,
                            "error_code": "BOOTSTRAP_APPLY_NO_REACHABLE_CHANGE",
                            "root_error_code": failure.error_code,
                            "stage": failure.stage,
                            "summary": (
                                "Bootstrap apply stopped after only unreferenced Git blob writes; "
                                "read-only reconciliation confirmed the destination default branch "
                                "is unchanged and no reachable repository change was recorded."
                            ),
                            "repository": request.repository,
                            "source_commit": source_commit,
                            "destination_base_sha": destination_base_sha,
                            "plan_digest": plan_digest,
                            "idempotency_key": idempotency_key,
                            "reconciliation_required": False,
                            "reconciliation": reconciliation,
                            "no_writes": False,
                            "writes_performed": True,
                            "reachable_writes_performed": False,
                            "automatic_replay_allowed": False,
                        })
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
                    "reconciliation": reconciliation,
                    "writes_may_have_occurred": True,
                })

            status = applied.get("status") if isinstance(applied, dict) else None
            if status == "PARTIAL" and existing_pr_context is not None:
                reconciliation = _reconcile_existing_pr_apply(
                    request.repository, plan, existing_pr_context, default_branch,
                    destination_base_sha, plan_digest, idempotency_key,
                )
                if reconciliation.get("verified") is True:
                    return _result("bootstrap.adoption", "ok", {
                        "adoption_status": "EXISTING_PR_UPDATED",
                        "template_update_mode": "apply",
                        "repository": request.repository,
                        "source_repository": BOOTSTRAP_SOURCE_REPOSITORY,
                        "source_commit": source_commit,
                        "destination_base_sha": destination_base_sha,
                        "plan_digest": plan_digest,
                        "idempotency_key": idempotency_key,
                        "pull_request_number": reconciliation["pull_request_number"],
                        "pull_request_url": reconciliation["pull_request_url"],
                        "head_sha": reconciliation["head_sha"],
                        "parent_shas": reconciliation["parent_shas"],
                        "verified_paths": reconciliation["verified_paths"],
                        "read_back_verified": True,
                        "reconciled_after_write": True,
                        "reconciliation_attempts": reconciliation["attempts"],
                        "reconciliation": reconciliation,
                        "no_writes": False,
                        "writes_performed": True,
                        "apply_result": {"status": "EXISTING_PR_UPDATED", "reconciled": True},
                    })
                return _result("bootstrap.adoption", "partial", {
                    "adoption_status": "PARTIAL",
                    "error_category": "APPLY_READBACK_RECONCILIATION_FAILED",
                    "error_code": "APPLY_READBACK_RECONCILIATION_FAILED",
                    "stage": "template_update_apply_reconciliation",
                    "repository": request.repository,
                    "source_commit": source_commit,
                    "destination_base_sha": destination_base_sha,
                    "plan_digest": plan_digest,
                    "idempotency_key": idempotency_key,
                    "reconciliation_required": True,
                    "reconciliation": reconciliation,
                    "writes_may_have_occurred": True,
                })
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
            if status in {"STALE_PREVIEW", "STALE_DESTINATION", "BLOCKED", "BLOCKED_TARGET_MERGE_POLICY"}:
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
