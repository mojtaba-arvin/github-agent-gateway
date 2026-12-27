"""Record terminal GH-021 evidence in a target manifest through a normal PR.

Gateway owns audit retrieval, exact-target read-back, branch/PR transport and
idempotency. The pinned Bootstrap helper is pure and only normalizes evidence.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .api_executor import GitHubAPIError, _result
from .task import TaskError
from .result_rendering import extract_result_json

GATEWAY_REPOSITORY = "mojtaba-arvin/github-agent-gateway"
MANIFEST_PATH = "bootstrap-manifest.json"


def _terminal_result(comments: list[dict[str, Any]], request_id: str) -> tuple[dict[str, Any], str]:
    matches = []
    for comment in comments:
        body = comment.get("body")
        if not isinstance(body, str) or "gateway-result:v1" not in body:
            continue
        marker = "JSON result:"
        if marker not in body:
            continue
        raw = body.split(marker, 1)[1].strip()
        parsed = extract_result_json(body)
        if parsed is None:
            continue
        if isinstance(parsed, dict) and parsed.get("request_id") == request_id:
            matches.append((parsed, raw))
    if len(matches) != 1:
        raise TaskError("exact audit request must have exactly one terminal Gateway result")
    return matches[0]


def _audit_from_issue(gateway_client: Any, issue_number: int, expected_request_id: str,
                      expected_idempotency_key: str, repository: str,
                      merged_pr_number: int, merge_sha: str) -> dict[str, Any]:
    issue_path = f"/repos/{GATEWAY_REPOSITORY}/issues/{issue_number}"
    issue = gateway_client.get(issue_path)
    if not isinstance(issue, dict) or "pull_request" in issue or issue.get("state") not in {"open", "closed"}:
        raise TaskError("audit evidence source must be a Gateway Issue, not a pull request")
    body = issue.get("body")
    if not isinstance(body, str) or not body.startswith("gateway-request:v1"):
        raise TaskError("audit issue does not contain a Gateway request envelope")
    try:
        envelope = json.loads(body.split("\n", 1)[1])
    except (IndexError, ValueError):
        raise TaskError("audit issue request envelope is malformed") from None
    if (
        envelope.get("request_id") != expected_request_id
        or envelope.get("operation") != "bootstrap.adoption"
        or envelope.get("target", {}).get("repository", "").casefold() != repository.casefold()
        or envelope.get("params", {}).get("operation") != "repository_admin_audit"
        or envelope.get("params", {}).get("merged_pr_number") != merged_pr_number
        or envelope.get("params", {}).get("merge_sha") != merge_sha
    ):
        raise TaskError("audit issue is not bound to the exact target, merged PR, SHA and request")
    comments = gateway_client.paginate(issue_path + "/comments?per_page=100")
    result, raw = _terminal_result(comments, expected_request_id)
    data = result.get("data")
    if (
        result.get("status") != "ok"
        or result.get("operation") != "bootstrap.adoption"
        or result.get("repository", "").casefold() != repository.casefold()
        or not isinstance(data, dict)
        or data.get("mode") != "repository_admin_audit"
        or data.get("request_id") != expected_request_id
        or data.get("idempotency_key") != expected_idempotency_key
        or data.get("target_repository", "").casefold() != repository.casefold()
        or data.get("merged_pr_number") != merged_pr_number
        or data.get("merge_sha") != merge_sha
    ):
        raise TaskError("terminal GH-021 result does not match the exact record request")
    return data


def _gh024_from_issue(gateway_client: Any, issue_number: int, authorization_issue_number: int,
                      repository: str, actor_id: int | None, readback_value: Any) -> dict[str, Any]:
    if issue_number != authorization_issue_number or type(actor_id) is not int or actor_id <= 0:
        raise TaskError("GH-024 requires an explicit authorization Issue authored by the authenticated Gateway actor")
    issue_path = f"/repos/{GATEWAY_REPOSITORY}/issues/{issue_number}"
    issue = gateway_client.get(issue_path)
    user = issue.get("user") if isinstance(issue, dict) and isinstance(issue.get("user"), dict) else {}
    if (
        not isinstance(issue, dict) or "pull_request" in issue
        or issue.get("state") not in {"open", "closed"}
        or type(user.get("id")) is not int or user.get("id") != actor_id
    ):
        raise TaskError("GH-024 authorization Issue identity or author is not verified")
    body = issue.get("body")
    if not isinstance(body, str) or not body.startswith("gateway-request:v1"):
        raise TaskError("GH-024 authorization Issue has no Gateway request envelope")
    try:
        envelope = json.loads(body.split("\n", 1)[1])
    except (IndexError, ValueError):
        raise TaskError("GH-024 authorization Issue envelope is malformed") from None
    request_id = envelope.get("request_id")
    if (
        not isinstance(request_id, str)
        or envelope.get("operation") != "rest.repository.auto_merge.update"
        or envelope.get("target", {}).get("repository", "").casefold() != repository.casefold()
        or envelope.get("params", {}).get("allow_auto_merge") is not True
    ):
        raise TaskError("GH-024 authorization Issue is not bound to the exact target and true setting")
    comments = gateway_client.paginate(issue_path + "/comments?per_page=100")
    matches = []
    for comment in comments:
        comment_body = comment.get("body")
        if not isinstance(comment_body, str) or "gateway-result:v1" not in comment_body:
            continue
        if f"Request: {request_id}" not in comment_body:
            continue
        parsed = None
        raw = comment_body
        if "JSON result:" in comment_body:
            raw = comment_body.split("JSON result:", 1)[1].strip()
            parsed = extract_result_json(comment_body)
            if parsed is None:
                continue
            if not isinstance(parsed, dict) or parsed.get("request_id") != request_id:
                continue
            terminal_status = parsed.get("status")
            data = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
        else:
            status_match = re.search(r"(?m)^Status: (failed|forbidden|unknown)$", comment_body)
            if not status_match:
                continue
            terminal_status = status_match.group(1)
            data = {}
        run_match = re.search(r"(?m)^Workflow run: (https://\S+)$", comment_body)
        if not run_match:
            continue
        matches.append((comment, parsed, raw, terminal_status, data, run_match.group(1)))
    if len(matches) != 1:
        raise TaskError("GH-024 authorization Issue must have exactly one correlated terminal result")
    comment, parsed, raw, terminal_status, data, run_url = matches[0]
    if terminal_status == "ok":
        if (
            not isinstance(parsed, dict)
            or parsed.get("capability_id") != "GH-024"
            or parsed.get("operation") != "rest.repository.auto_merge.update"
            or parsed.get("repository", "").casefold() != repository.casefold()
            or data.get("verified") is not True
            or data.get("allow_auto_merge") is not True
        ):
            raise TaskError("successful GH-024 result does not verify allow_auto_merge=true")
    elif terminal_status not in {"failed", "forbidden", "unknown"}:
        raise TaskError("GH-024 terminal result status is not recognized")
    comment_id = comment.get("id")
    if type(comment_id) is not int or comment_id <= 0:
        raise TaskError("GH-024 terminal result comment identity is unavailable")
    return {
        "request_id": request_id,
        "terminal_status": terminal_status,
        "data": data,
        "issue_number": issue_number,
        "authorization_issue_number": authorization_issue_number,
        "run_url": run_url,
        "result_url": f"https://github.com/{GATEWAY_REPOSITORY}/issues/{issue_number}#issuecomment-{comment_id}",
        "result_sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        "readback_value": readback_value if type(readback_value) is bool else None,
        "readback_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }


def _read_branch_protection(client: Any, repository_path: str, branch: str) -> tuple[str, Any]:
    try:
        value = client.get(repository_path + "/branches/" + quote(branch, safe="") + "/protection")
        return "CONFIGURED", value
    except GitHubAPIError as exc:
        if exc.status == 404:
            return "NOT_CONFIGURED", None
        raise


def _record_prs_path(repository: str, branch: str, default_branch: str) -> str:
    owner = repository.split("/", 1)[0]
    head = quote(owner + ":" + branch, safe="")
    base = quote(default_branch, safe="")
    return f"/pulls?state=all&head={head}&base={base}&per_page=10"


def _record_branch_name(
    repository: str, merge_sha: str, idempotency_key: str, tracking_issue_number: int | None = None
) -> str:
    if tracking_issue_number is not None:
        if type(tracking_issue_number) is not int or tracking_issue_number <= 0:
            raise TaskError("tracking_issue_number must be a positive integer")
        return f"chore/issue-{tracking_issue_number}"
    key = hashlib.sha256(
        (repository.casefold() + "|" + merge_sha + "|" + idempotency_key).encode("utf-8")
    ).hexdigest()[:16]
    return "chore/issue-8245-repository-admin-evidence-" + key


def _validate_tracking_issue(client: Any, repo_path: str, tracking_issue_number: int) -> None:
    if type(tracking_issue_number) is not int or tracking_issue_number <= 0:
        raise TaskError("tracking_issue_number must be a positive integer")
    issue = client.get(repo_path + f"/issues/{tracking_issue_number}")
    if not isinstance(issue, dict) or "pull_request" in issue or issue.get("state") != "open":
        raise TaskError("tracking_issue_number must identify an open Issue in the exact target repository")
    title = issue.get("title")
    if not isinstance(title, str) or re.match(r"^chore(?:\\([a-z0-9]+(?:-[a-z0-9]+)*\\))?: ", title) is None:
        raise TaskError("tracking Issue title must use the chore type for a chore/issue-N evidence branch")


def _record_pr_body(marker: str, audit_issue_number: int, tracking_issue_number: int | None = None) -> str:
    body = (
        "## Summary\\n"
        "- Record terminal GH-021 administrative audit evidence in the Bootstrap manifest.\\n"
        "- Re-read target settings, rulesets, and default-branch protection independently.\\n"
        "- No repository settings or protections are changed.\\n\\n"
        f"{marker}\\n\\n"
        f"Audit issue: https://github.com/{GATEWAY_REPOSITORY}/issues/{audit_issue_number}\\n"
    )
    if tracking_issue_number is not None:
        body += f"Closes #{tracking_issue_number}\\n"
    return body


def _record_marker(repository: str, merge_sha: str, idempotency_key: str) -> str:
    return f"Gateway-Repository-Admin-Record: {repository}:{merge_sha}:{idempotency_key}"


def _manifest_commit_payload(canonical: str, manifest_sha: str, branch: str) -> dict[str, Any]:
    identity = {"name": "Mojtaba Arvin", "email": "m.arvin@live.com"}
    return {
        "message": "chore(repository-admin): record verified audit evidence",
        "content": base64.b64encode(canonical.encode("utf-8")).decode("ascii"),
        "sha": manifest_sha,
        "branch": branch,
        "author": identity,
        "committer": identity,
    }


def _serialize_manifest(manifest: dict[str, Any]) -> str:
    """Serialize without reordering repository-owned keys or rewriting the existing manifest."""
    return json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"


def _load_recorder() -> Any:
    root_value = os.environ.get("BOOTSTRAP_SOURCE_ROOT")
    if not isinstance(root_value, str) or not root_value:
        raise TaskError("pinned Bootstrap source checkout is unavailable")
    root = Path(root_value).resolve()
    helper_dir = root / "scripts" / "github-repository-bootstrap"
    if not helper_dir.is_dir():
        raise TaskError("pinned Bootstrap evidence recorder is unavailable")
    sys.path.insert(0, str(helper_dir))
    try:
        import repository_admin_evidence
    except Exception as exc:
        raise TaskError("pinned Bootstrap evidence recorder could not be imported") from exc
    return repository_admin_evidence.record_repository_admin_evidence


def execute(request: Any, *, client: Any, gateway_token: str | None,
            target_info: dict[str, Any], repository_id: int, actor_id: int | None = None) -> dict[str, Any]:
    p = request.params
    repository = request.repository
    repo_path = f"/repos/{repository}"
    if not isinstance(gateway_token, str) or not gateway_token:
        raise TaskError("Gateway issue-read token is unavailable")
    if (
        target_info.get("full_name", "").casefold() != repository.casefold()
        or type(target_info.get("id")) is not int
        or target_info.get("id") != repository_id
    ):
        raise TaskError("target repository identity does not match the authenticated installation")
    default_branch = target_info.get("default_branch")
    if not isinstance(default_branch, str) or not default_branch:
        raise TaskError("target default branch is unavailable")
    tracking_issue_number = p.get("tracking_issue_number")
    branch = _record_branch_name(repository, p["merge_sha"], p["idempotency_key"], tracking_issue_number)
    marker = _record_marker(repository, p["merge_sha"], p["idempotency_key"])
    existing_prs = client.paginate(repo_path + _record_prs_path(repository, branch, default_branch))
    marker_matches = [
        item for item in existing_prs
        if marker in str(item.get("body") or "")
    ]
    if any(item.get("head", {}).get("ref") != branch for item in marker_matches):
        raise TaskError("a conflicting manifest evidence PR exists for this merge SHA and idempotency key")
    matching = [item for item in marker_matches if item.get("head", {}).get("ref") == branch]
    if len(matching) > 1:
        raise TaskError("conflicting duplicate manifest evidence PRs exist")
    if matching:
        pr = matching[0]
        if pr.get("merged") is True or pr.get("merged_at") is not None:
            merged_manifest = client.get(repo_path + "/contents/" + MANIFEST_PATH + "?ref=" + quote(default_branch, safe=""))
            if merged_manifest.get("encoding") != "base64" or not isinstance(merged_manifest.get("content"), str):
                raise TaskError("merged evidence PR has no readable default-branch manifest")
            merged_data = json.loads(base64.b64decode(merged_manifest["content"], validate=False).decode("utf-8"))
            admin = merged_data.get("repository_administration") if isinstance(merged_data, dict) else None
            observed_state = admin.get("observed") if isinstance(admin, dict) else None
            evidence = observed_state.get("evidence") if isinstance(observed_state, dict) else None
            if (
                not isinstance(evidence, dict)
                or evidence.get("audit_idempotency_key") != p["audit_idempotency_key"]
                or evidence.get("source_merge_sha") != p["merge_sha"]
                or evidence.get("source_merged_pr_number") != p["merged_pr_number"]
                or evidence.get("audit_request_id") != p["audit_request_id"]
            ):
                raise TaskError("merged evidence PR is not reflected in the current target manifest")
            return _result("bootstrap.adoption", "already_applied", {
                "mode": "repository_admin_record", "repository": repository,
                "pull_request_number": pr.get("number"), "pull_request_url": pr.get("html_url"),
                "base_sha": pr.get("base", {}).get("sha"), "head_sha": pr.get("head", {}).get("sha"),
                "audit_request_id": p["audit_request_id"], "mutation_performed": False,
                "target_manifest_updated": True,
            })
        head = pr.get("head") if isinstance(pr.get("head"), dict) else {}
        base = pr.get("base") if isinstance(pr.get("base"), dict) else {}
        if (
            pr.get("state") != "open"
            or (head.get("repo") or {}).get("full_name", "").casefold() != repository.casefold()
            or (base.get("repo") or {}).get("full_name", "").casefold() != repository.casefold()
            or base.get("ref") != default_branch
            or base.get("sha") != p["destination_base_sha"]
            or not re.fullmatch(r"[0-9a-f]{40}", str(head.get("sha") or ""))
        ):
            raise TaskError("the deterministic evidence PR does not match the exact target/base/head binding")
        return _result("bootstrap.adoption", "already_applied", {
            "mode": "repository_admin_record", "repository": repository,
            "pull_request_number": pr.get("number"), "pull_request_url": pr.get("html_url"),
            "base_sha": base.get("sha"), "head_sha": head.get("sha"),
            "audit_request_id": p["audit_request_id"], "mutation_performed": False,
        })
    current = client.get(repo_path)
    if current.get("full_name", "").casefold() != repository.casefold() or current.get("id") != repository_id:
        raise TaskError("independent repository read-back returned a different target")
    base_commit = client.get(repo_path + "/commits/" + quote(default_branch, safe=""))
    base_sha = base_commit.get("sha")
    if base_sha != p["destination_base_sha"]:
        raise TaskError("target default branch changed after the record request was prepared")

    gateway_client = type(client)(gateway_token)
    audit = _audit_from_issue(
        gateway_client, p["audit_issue_number"], p["audit_request_id"],
        p["audit_idempotency_key"], repository, p["merged_pr_number"], p["merge_sha"],
    )
    if (
        audit.get("target_repository_id") != repository_id
        or audit.get("default_branch") != default_branch
        or audit.get("manifest_blob_sha") is None
    ):
        raise TaskError("terminal audit evidence does not match the authenticated target repository")

    settings = {
        "allow_auto_merge": current.get("allow_auto_merge"),
        "delete_branch_on_merge": current.get("delete_branch_on_merge"),
        "allow_merge_commit": current.get("allow_merge_commit"),
        "allow_rebase_merge": current.get("allow_rebase_merge"),
        "allow_squash_merge": current.get("allow_squash_merge"),
    }
    rulesets = client.paginate(repo_path + "/rulesets?per_page=100")
    rulesets_sha256 = hashlib.sha256(
        json.dumps(rulesets, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    branch_state, _ = _read_branch_protection(client, repo_path, default_branch)
    if (
        settings != audit.get("settings")
        or rulesets_sha256 != audit.get("rulesets_sha256")
        or branch_state != audit.get("branch_protection_state")
    ):
        raise TaskError("independent administrative read-back differs from the terminal GH-021 audit")

    contents = client.get(repo_path + "/contents/" + MANIFEST_PATH + "?ref=" + quote(default_branch, safe=""))
    if contents.get("encoding") != "base64" or not isinstance(contents.get("content"), str):
        raise TaskError("current target manifest is not a readable base64 content object")
    manifest_bytes = base64.b64decode(contents["content"], validate=False)
    manifest = json.loads(manifest_bytes.decode("utf-8"))
    if (
        not isinstance(manifest, dict)
        or manifest.get("repository", "").casefold() != repository.casefold()
        or contents.get("sha") is None
    ):
        raise TaskError("current target manifest identity or blob SHA is invalid")
    if contents.get("sha") != audit.get("manifest_blob_sha"):
        raise TaskError("manifest changed since the terminal audit; a fresh GH-021 audit is required")

    record = {
        "repository": repository,
        "status": audit["status"],
        "audit_status": audit["audit_status"],
        "merged_pr_number": p["merged_pr_number"],
        "merge_sha": p["merge_sha"],
        "request_id": p["audit_request_id"],
        "idempotency_key": p["audit_idempotency_key"],
        "observed_at": audit["observed_at"],
        "manifest_blob_sha": contents["sha"],
        "gateway_sha": audit["gateway_sha"],
        "rulesets_sha256": rulesets_sha256,
        "target_repository_id": repository_id,
        "settings": settings,
        "rulesets": audit["rulesets"],
        "branch_protection_state": branch_state,
    }
    gh024_result = None
    if p.get("gh024_issue_number") is not None:
        gh024_result = _gh024_from_issue(
            gateway_client, p["gh024_issue_number"], p["authorization_issue_number"],
            repository, actor_id, settings.get("allow_auto_merge"),
        )
    recorder = _load_recorder()
    updated_manifest = recorder(manifest, record, gh024_result)
    if updated_manifest == manifest:
        return _result("bootstrap.adoption", "already_applied", {
            "mode": "repository_admin_record", "repository": repository,
            "audit_request_id": p["audit_request_id"], "mutation_performed": False,
            "reason": "MANIFEST_ALREADY_CONTAINS_EXACT_AUDIT_EVIDENCE",
        })

    canonical = _serialize_manifest(updated_manifest)
    refs_path = repo_path + "/git/ref/heads/" + quote(branch, safe="/")
    try:
        client.request("POST", repo_path + "/git/refs", {"ref": "refs/heads/" + branch, "sha": base_sha})
        branch_needs_commit = True
    except GitHubAPIError as exc:
        if exc.status != 422:
            raise
        existing_ref = client.get(refs_path)
        existing_head = existing_ref.get("object", {}).get("sha")
        if not isinstance(existing_head, str) or not re.fullmatch(r"[0-9a-f]{40}", existing_head):
            raise TaskError("deterministic evidence branch has no valid head SHA")
        existing_file = client.get(repo_path + "/contents/" + MANIFEST_PATH + "?ref=" + quote(branch, safe=""))
        if existing_file.get("encoding") != "base64" or not isinstance(existing_file.get("content"), str):
            raise TaskError("existing deterministic evidence branch has no readable manifest")
        existing_bytes = base64.b64decode(existing_file["content"], validate=False)
        if existing_bytes.decode("utf-8") == canonical:
            branch_needs_commit = False
        elif existing_file.get("sha") == contents.get("sha"):
            branch_needs_commit = True
        else:
            raise TaskError("deterministic evidence branch exists with conflicting manifest content")
    if branch_needs_commit:
        payload = _manifest_commit_payload(canonical, contents["sha"], branch)
        client.request("PUT", repo_path + "/contents/" + MANIFEST_PATH, payload)
    if tracking_issue_number is not None:
        _validate_tracking_issue(client, repo_path, tracking_issue_number)
    pr_body = _record_pr_body(marker, p["audit_issue_number"], tracking_issue_number)
    pr_payload = {
        "title": "chore(repository-admin): record verified audit evidence",
        "head": branch,
        "base": default_branch,
        "body": pr_body,
        "maintainer_can_modify": False,
    }
    pr, _ = client.request("POST", repo_path + "/pulls", pr_payload, retryable=False)
    if not isinstance(pr, dict) or type(pr.get("number")) is not int or not pr.get("html_url"):
        raise TaskError("manifest evidence pull request creation returned an incomplete response")
    return _result("bootstrap.adoption", "ok", {
        "mode": "repository_admin_record", "repository": repository,
        "pull_request_number": pr["number"], "pull_request_url": pr["html_url"],
        "base_sha": p["destination_base_sha"], "head_sha": pr.get("head", {}).get("sha"),
        "audit_request_id": p["audit_request_id"], "audit_idempotency_key": p["audit_idempotency_key"],
        "terminal_audit_status": audit["status"], "mutation_performed": False,
        "target_manifest_updated": True,
    })
