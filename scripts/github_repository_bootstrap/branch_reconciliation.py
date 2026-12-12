#!/usr/bin/env python3
"""Deterministically reconcile complete branch/PR inventories and direct PR-head refs.

This module is deliberately pure: it performs no GitHub requests and mutates no refs.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
STATES = {"MATCHED", "PR_HEAD_RESOLVED", "UNRESOLVED", "STALE", "INVENTORY_INCOMPLETE"}


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _normalise_ref(value: Any) -> str:
    _require(isinstance(value, str) and bool(value.strip()), "ref must be a non-empty string")
    ref = value.strip()
    if ref.startswith("refs/"):
        return ref
    if ref.startswith("heads/"):
        return "refs/" + ref
    return "refs/heads/" + ref


def _validate_snapshot(snapshot: dict[str, Any]) -> None:
    _require(isinstance(snapshot, dict), "snapshot must be an object")
    _require(snapshot.get("schema_version") == 1, "schema_version must be 1")
    repository = snapshot.get("repository")
    _require(isinstance(repository, dict), "repository must be an object")
    _require(isinstance(repository.get("full_name"), str) and "/" in repository["full_name"],
             "repository.full_name must be owner/name")
    _require(isinstance(repository.get("default_branch"), str) and repository["default_branch"],
             "repository.default_branch is required")
    _require(isinstance(repository.get("default_branch_sha"), str)
             and SHA_RE.fullmatch(repository["default_branch_sha"]),
             "repository.default_branch_sha must be a full 40-character SHA")
    for key in ("branch_inventory", "pull_request_inventory"):
        inventory = snapshot.get(key)
        _require(isinstance(inventory, dict), f"{key} must be an object")
        _require(type(inventory.get("complete")) is bool, f"{key}.complete must be boolean")
        _require(isinstance(inventory.get("pages"), list), f"{key}.pages must be an array")
        rows_key = "branches" if key == "branch_inventory" else "pull_requests"
        _require(isinstance(inventory.get(rows_key), list), f"{key}.{rows_key} must be an array")
    _require(isinstance(snapshot.get("direct_ref_observations"), list),
             "direct_ref_observations must be an array")
    for pr in snapshot["pull_request_inventory"]["pull_requests"]:
        _require(isinstance(pr, dict), "pull request entries must be objects")
        _require(type(pr.get("number")) is int and pr["number"] > 0,
                 "pull request number must be a positive integer")
        _require(pr.get("state") == "open", "pull request inventory must contain open PRs only")
        for field in ("head_repository_full_name", "head_ref", "base_repository_full_name", "base_ref"):
            _require(isinstance(pr.get(field), str) and pr[field],
                     f"pull request {field} is required")
        for field in ("head_sha", "base_sha"):
            _require(isinstance(pr.get(field), str) and SHA_RE.fullmatch(pr[field]),
                     f"pull request {field} must be a full 40-character SHA")
        _require(type(pr.get("draft")) is bool, "pull request draft must be boolean")
        _require(pr.get("review_state") is None or isinstance(pr.get("review_state"), str),
                 "pull request review_state must be a string or null")
        _require(pr.get("mergeable") is None or type(pr.get("mergeable")) is bool,
                 "pull request mergeable must be boolean or null")
        _require(pr.get("updated_at") is None or isinstance(pr.get("updated_at"), str),
                 "pull request updated_at must be a string or null")


def reconcile_inventory(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Return deterministic PR-head reconciliation without inferring absent refs."""
    _validate_snapshot(snapshot)
    repository = snapshot["repository"]["full_name"]
    repository_key = repository.casefold()
    branch_inventory = snapshot["branch_inventory"]
    pr_inventory = snapshot["pull_request_inventory"]
    complete = branch_inventory["complete"] and pr_inventory["complete"]

    branch_rows = []
    branch_index: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for branch in branch_inventory["branches"]:
        _require(isinstance(branch, dict), "branch entries must be objects")
        name = branch.get("repository_full_name", repository)
        ref = _normalise_ref(branch.get("ref"))
        sha = branch.get("sha")
        _require(isinstance(name, str) and "/" in name, "branch repository_full_name must be owner/name")
        _require(isinstance(sha, str) and SHA_RE.fullmatch(sha), "branch sha must be a full 40-character SHA")
        key = (name.casefold(), ref)
        branch_index.setdefault(key, []).append(branch)
        branch_rows.append({
            "repository_full_name": name,
            "ref": ref,
            "sha": sha,
            "protected": branch.get("protected"),
            "open_pr_numbers": [],
        })

    direct_index: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for observation in snapshot["direct_ref_observations"]:
        _require(isinstance(observation, dict), "direct-ref observations must be objects")
        name = observation.get("repository_full_name")
        _require(isinstance(name, str) and "/" in name,
                 "direct-ref repository_full_name must be owner/name")
        ref = _normalise_ref(observation.get("ref"))
        status = observation.get("status")
        _require(status in {"resolved", "not_found", "failed"},
                 "direct-ref status must be resolved, not_found, or failed")
        sha = observation.get("sha")
        if status == "resolved":
            _require(isinstance(sha, str) and SHA_RE.fullmatch(sha),
                     "resolved direct refs require a full 40-character SHA")
        direct_index.setdefault((name.casefold(), ref), []).append(observation)

    pr_head_rows = []
    counts = {state: 0 for state in STATES}
    for pr in sorted(pr_inventory["pull_requests"], key=lambda item: int(item.get("number", 0))):
        _require(isinstance(pr, dict), "pull request entries must be objects")
        number = pr.get("number")
        _require(type(number) is int and number > 0, "pull request number must be a positive integer")
        head_repository = pr.get("head_repository_full_name")
        _require(isinstance(head_repository, str) and "/" in head_repository,
                 "head_repository_full_name must be owner/name")
        head_ref = _normalise_ref(pr.get("head_ref"))
        head_sha = pr.get("head_sha")
        _require(isinstance(head_sha, str) and SHA_RE.fullmatch(head_sha),
                 "pull request head_sha must be a full 40-character SHA")
        key = (head_repository.casefold(), head_ref)
        listed = branch_index.get(key, [])
        observed = direct_index.get(key, [])

        if not complete:
            state, reason = "INVENTORY_INCOMPLETE", "branch or open-PR pagination is incomplete"
            direct_status, direct_sha = None, None
        elif len(observed) == 0:
            state, reason = "UNRESOLVED", "DIRECT_REF_MISSING"
            direct_status, direct_sha = None, None
        elif len(observed) > 1:
            signatures = {(item.get("status"), item.get("sha")) for item in observed}
            if len(signatures) != 1:
                state, reason = "STALE", "conflicting direct-ref observations"
            else:
                state, reason = "UNRESOLVED", "duplicate direct-ref observations require investigation"
            direct_status, direct_sha = observed[-1].get("status"), observed[-1].get("sha")
        else:
            direct_status, direct_sha = observed[0].get("status"), observed[0].get("sha")
            if direct_status == "not_found":
                state, reason = "UNRESOLVED", "REF_ABSENT"
            elif direct_status == "failed":
                state, reason = "UNRESOLVED", "DIRECT_REF_LOOKUP_FAILED"
            elif direct_sha != head_sha:
                state, reason = "STALE", "direct ref SHA differs from the PR head SHA"
            elif listed and any(item.get("sha") != direct_sha for item in listed):
                state, reason = "STALE", "branch inventory SHA differs from direct ref SHA"
            elif len({item.get("sha") for item in listed}) > 1:
                state, reason = "STALE", "branch inventory contains conflicting entries for the PR head"
            elif listed:
                state, reason = "MATCHED", "branch inventory and direct ref agree with the PR head"
            else:
                state, reason = "PR_HEAD_RESOLVED", "direct ref resolves the PR head omitted from branch inventory"

        counts[state] += 1
        for row in branch_rows:
            if row["repository_full_name"].casefold() == head_repository.casefold() and row["ref"] == head_ref:
                row["open_pr_numbers"].append(number)
        pr_head_rows.append({
            "pull_number": number,
            "pull_request_state": pr["state"],
            "state": state,
            "head_repository_full_name": head_repository,
            "head_ref": head_ref,
            "pr_head_sha": head_sha,
            "base_repository_full_name": pr["base_repository_full_name"],
            "base_ref": pr["base_ref"],
            "base_sha": pr["base_sha"],
            "draft": pr["draft"],
            "review_state": pr["review_state"],
            "mergeable": pr["mergeable"],
            "updated_at": pr["updated_at"],
            "branch_inventory_shas": sorted({item.get("sha") for item in listed}),
            "direct_ref_observations": [dict(item) for item in observed],
            "direct_ref_status": direct_status,
            "direct_ref_sha": direct_sha,
            "reconciliation_state": state,
            "reason": reason,
            "ref_absent": reason == "REF_ABSENT",
        })

    branch_rows.sort(key=lambda row: (row["repository_full_name"].casefold(), row["ref"]))
    return {
        "schema_version": 1,
        "repository": dict(snapshot["repository"]),
        "inventory_complete": complete,
        "branch_rows": branch_rows,
        "pr_head_rows": pr_head_rows,
        "summary": {
            "branch_count": len(branch_rows),
            "open_pr_count": len(pr_head_rows),
            "reconciliation_counts": {key: counts[key] for key in sorted(counts)},
        },
        "pagination": {
            "branch_inventory": {"complete": branch_inventory["complete"], "pages": branch_inventory["pages"]},
            "pull_request_inventory": {"complete": pr_inventory["complete"], "pages": pr_inventory["pages"]},
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path, help="JSON file matching branch-inventory-reconciliation-v1.schema.json")
    args = parser.parse_args()
    try:
        snapshot = json.loads(args.snapshot.read_text(encoding="utf-8"))
        print(json.dumps(reconcile_inventory(snapshot), indent=2, sort_keys=True))
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"branch inventory reconciliation failed: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
