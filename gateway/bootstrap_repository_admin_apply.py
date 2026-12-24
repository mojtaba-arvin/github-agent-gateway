"""Apply Bootstrap's canonical branch-name Ruleset after verified initialization."""
from __future__ import annotations

from typing import Any
import re
from urllib.parse import quote

from .api_executor import GitHubAPIError, _result

RULESET_NAME = "canonical-branch-naming"
BOOTSTRAP_RULESET_SOURCE_SHA = "91c08240e8e767d795540ff3d0b57417e63f4e3f"
BRANCH_NAME_PATTERN = r"^(main|(feat|fix|test|docs|refactor|perf|ci|build|chore|audit|quality)/issue-[1-9][0-9]*(?:-recovery-[1-9][0-9]*)?)$"


def _ruleset_payload() -> dict[str, Any]:
    return {
        "name": RULESET_NAME,
        "target": "branch",
        "enforcement": "active",
        "conditions": {"ref_name": {"include": ["~ALL"], "exclude": []}},
        "rules": [{
            "type": "branch_name_pattern",
            "parameters": {
                "name": "Canonical Bootstrap branch names",
                "negate": False,
                "operator": "regex",
                "pattern": BRANCH_NAME_PATTERN,
            },
        }],
        "bypass_actors": [],
    }


def _matches(actual: Any, expected: dict[str, Any]) -> bool:
    if not isinstance(actual, dict):
        return False
    return all(actual.get(key) == expected[key] for key in (
        "name", "target", "enforcement", "conditions", "rules", "bypass_actors"
    ))


def execute(
    request: Any,
    *,
    client: Any,
    target_info: dict[str, Any],
    repository_id: int,
    actor_id: int | None,
    actor_login: str | None,
) -> dict[str, Any]:
    """Install exactly one all-branches naming Ruleset; never mutate a conflicting one."""
    repo = f"/repos/{request.repository}"
    p = request.params
    default_branch = target_info.get("default_branch")
    if (
        target_info.get("full_name", "").casefold() != request.repository.casefold()
        or type(target_info.get("id")) is not int
        or target_info.get("id") != repository_id
        or not isinstance(default_branch, str)
        or not default_branch
        or type(actor_id) is not int
        or actor_id <= 0
        or not isinstance(actor_login, str)
        or not actor_login
    ):
        return _result("bootstrap.adoption", "error", {
            "mode": "repository_admin_apply",
            "adoption_status": "BLOCKED",
            "reason": "TARGET_OR_ACTOR_IDENTITY_UNAVAILABLE",
            "writes_performed": False,
        })

    try:
        permission = client.get(
            repo + "/collaborators/" + quote(actor_login, safe="") + "/permission"
        )
        user = permission.get("user") if isinstance(permission, dict) else None
        if (
            not isinstance(user, dict)
            or user.get("login", "").casefold() != actor_login.casefold()
            or user.get("id") != actor_id
            or permission.get("permission") != "admin"
        ):
            return _result("bootstrap.adoption", "error", {
                "mode": "repository_admin_apply",
                "adoption_status": "BLOCKED",
                "reason": "REQUESTER_IS_NOT_EFFECTIVE_REPOSITORY_ADMIN",
                "writes_performed": False,
            })

        pr = client.get(repo + f"/pulls/{p['initialization_pr_number']}")
        base = pr.get("base") if isinstance(pr, dict) else {}
        head = pr.get("head") if isinstance(pr, dict) else {}
        base_repo = base.get("repo") if isinstance(base, dict) and isinstance(base.get("repo"), dict) else {}
        head_repo = head.get("repo") if isinstance(head, dict) and isinstance(head.get("repo"), dict) else {}
        if (
            pr.get("state") != "open"
            or pr.get("merged") is True
            or not isinstance(head.get("ref"), str)
            or not re.fullmatch(BRANCH_NAME_PATTERN, head["ref"])
            or base_repo.get("full_name", "").casefold() != request.repository.casefold()
            or base.get("ref") != default_branch
            or head_repo.get("full_name", "").casefold() != request.repository.casefold()
            or head.get("sha") != p["initialization_pr_head_sha"]
        ):
            return _result("bootstrap.adoption", "error", {
                "mode": "repository_admin_apply",
                "adoption_status": "BLOCKED",
                "reason": "INITIALIZATION_PR_BINDING_MISMATCH",
                "writes_performed": False,
            })

        check_data = client.get(
            repo + "/commits/" + p["initialization_pr_head_sha"] + "/check-runs?per_page=100"
        )
        check_runs = check_data.get("check_runs") if isinstance(check_data, dict) else None
        total_count = check_data.get("total_count") if isinstance(check_data, dict) else None
        if (
            not isinstance(check_runs, list)
            or type(total_count) is not int
            or total_count != len(check_runs)
        ):
            return _result("bootstrap.adoption", "error", {
                "mode": "repository_admin_apply",
                "adoption_status": "BLOCKED",
                "reason": "EXACT_HEAD_CHECK_INVENTORY_INCOMPLETE",
                "writes_performed": False,
            })
        gates = [
            item for item in check_runs
            if isinstance(item, dict)
            and item.get("name") == "PR gate"
            and item.get("head_sha") == p["initialization_pr_head_sha"]
        ]
        if not gates:
            return _result("bootstrap.adoption", "error", {
                "mode": "repository_admin_apply",
                "adoption_status": "BLOCKED",
                "reason": "EXACT_HEAD_PR_GATE_MISSING",
                "writes_performed": False,
            })
        latest_gate = max(gates, key=lambda item: int(item.get("id", 0)))
        if latest_gate.get("status") != "completed" or latest_gate.get("conclusion") != "success":
            return _result("bootstrap.adoption", "error", {
                "mode": "repository_admin_apply",
                "adoption_status": "BLOCKED",
                "reason": "EXACT_HEAD_PR_GATE_NOT_SUCCESSFUL",
                "writes_performed": False,
            })

        expected = _ruleset_payload()
        rulesets = client.paginate(repo + "/rulesets?per_page=100")
        matches = [item for item in rulesets if item.get("name") == RULESET_NAME]
        if len(matches) > 1:
            return _result("bootstrap.adoption", "error", {
                "mode": "repository_admin_apply",
                "adoption_status": "BLOCKED",
                "reason": "AMBIGUOUS_EXISTING_RULESET",
                "writes_performed": False,
            })
        created = False
        if matches:
            ruleset_id = matches[0].get("id")
            if type(ruleset_id) is not int or not _matches(client.get(repo + f"/rulesets/{ruleset_id}"), expected):
                return _result("bootstrap.adoption", "error", {
                    "mode": "repository_admin_apply",
                    "adoption_status": "BLOCKED",
                    "reason": "EXISTING_RULESET_CONFLICT",
                    "writes_performed": False,
                })
        else:
            result, _ = client.request("POST", repo + "/rulesets", expected)
            ruleset_id = result.get("id") if isinstance(result, dict) else None
            if type(ruleset_id) is not int or ruleset_id <= 0:
                return _result("bootstrap.adoption", "error", {
                    "mode": "repository_admin_apply",
                    "adoption_status": "UNKNOWN",
                    "reason": "RULESET_CREATE_RESPONSE_INVALID",
                    "writes_performed": True,
                })
            created = True

        readback = client.get(repo + f"/rulesets/{ruleset_id}")
        if not _matches(readback, expected):
            return _result("bootstrap.adoption", "error", {
                "mode": "repository_admin_apply",
                "adoption_status": "UNKNOWN",
                "reason": "RULESET_READBACK_MISMATCH",
                "ruleset_id": ruleset_id,
                "writes_performed": created,
            })
        return _result("bootstrap.adoption", "ok", {
            "mode": "repository_admin_apply",
            "adoption_status": "APPLIED_VERIFIED" if created else "ALREADY_CONFIGURED",
            "repository": request.repository,
            "ruleset_id": ruleset_id,
            "ruleset_name": RULESET_NAME,
            "bootstrap_source_sha": BOOTSTRAP_RULESET_SOURCE_SHA,
            "initialization_pr_number": p["initialization_pr_number"],
            "initialization_pr_head_sha": p["initialization_pr_head_sha"],
            "pr_gate_check_run_id": latest_gate.get("id"),
            "writes_performed": created,
            "readback_verified": True,
        })
    except GitHubAPIError as exc:
        status = "FORBIDDEN" if exc.status in {401, 403} else "UNKNOWN"
        return _result("bootstrap.adoption", "error", {
            "mode": "repository_admin_apply",
            "adoption_status": status,
            "reason": "GITHUB_ADMINISTRATION_API_FAILED",
            "http_status": exc.status,
            "writes_performed": False,
        })
