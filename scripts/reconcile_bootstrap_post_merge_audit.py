"""Poll merged Bootstrap Template Update PRs and request an exact read-only admin audit."""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.parse
from typing import Any

from scripts.process_gateway_queue import QueueAPIError, api, matching_results

REQUEST_MARKER = "gateway-request:v1"
AUDIT_MARKER = "gateway-post-merge-audit:v1"
AUDIT_RESULT_MARKER = "gateway-post-merge-audit-result:v1"
CANCEL_RESULT_MARKER = "gateway-cancel-reconcile-result:v1"
WAITING_STATUSES = {
    "PULL_REQUEST_CREATED",
    "EXISTING_PR",
    "EXISTING_PR_UPDATED",
    "EXISTING_PR_ALREADY_UPDATED",
}
FINAL_AUDIT_STATUSES = {"MATCH", "NEEDS_UPDATE", "NOT_CONFIGURED", "FORBIDDEN", "UNKNOWN"}


def parse_request_body(body: object) -> dict[str, Any] | None:
    if not isinstance(body, str) or not body.startswith(REQUEST_MARKER):
        return None
    try:
        value = json.loads(body.split(REQUEST_MARKER, 1)[1].strip())
    except (ValueError, TypeError):
        return None
    return value if isinstance(value, dict) else None


def template_update_context(issue: dict[str, Any], comments: list[dict[str, Any]]) -> dict[str, Any] | None:
    request = parse_request_body(issue.get("body"))
    if not isinstance(request, dict) or request.get("operation") != "bootstrap.adoption":
        return None
    params = request.get("params")
    request_id = request.get("request_id")
    if not isinstance(params, dict) or params.get("operation") != "template_update_apply":
        return None
    if not isinstance(request_id, str) or not request_id:
        return None
    matches = matching_results(comments, request_id)
    if not matches:
        return None
    result = matches[-1][1]
    if result.get("status") != "ok":
        return None
    payload = result.get("payload")
    data = payload.get("data") if isinstance(payload, dict) else None
    if (
        not isinstance(payload, dict)
        or payload.get("operation") != "bootstrap.adoption"
        or not isinstance(data, dict)
        or data.get("template_update_mode") != "apply"
        or data.get("adoption_status") not in WAITING_STATUSES
        or type(data.get("pull_request_number")) is not int
        or data["pull_request_number"] <= 0
    ):
        return None
    target = request.get("target")
    repository = target.get("repository") if isinstance(target, dict) else None
    if not isinstance(repository, str) or repository.count("/") != 1:
        return None
    return {
        "source_issue_number": issue.get("number"),
        "source_request_id": request_id,
        "target_repository": repository,
        "pull_request_number": data["pull_request_number"],
    }


def workflow_cancel_context(issue: dict[str, Any], comments: list[dict[str, Any]]) -> dict[str, Any] | None:
    request = parse_request_body(issue.get("body"))
    if not isinstance(request, dict) or request.get("operation") != "workflow.run.cancel":
        return None
    params = request.get("params")
    request_id = request.get("request_id")
    target = request.get("target")
    repository = target.get("repository") if isinstance(target, dict) else None
    run_id = params.get("run_id") if isinstance(params, dict) else None
    if (
        not isinstance(request_id, str)
        or not isinstance(repository, str)
        or repository.count("/") != 1
        or type(run_id) is not int
        or run_id <= 0
    ):
        return None
    matches = matching_results(comments, request_id)
    if not matches:
        return None
    result = matches[-1][1]
    payload = result.get("payload")
    data = payload.get("data") if isinstance(payload, dict) else None
    if (
        result.get("status") != "partial"
        or not isinstance(payload, dict)
        or payload.get("operation") != "workflow.run.cancel"
        or not isinstance(data, dict)
        or data.get("run_id") != run_id
        or data.get("outcome") != "cancellation_pending"
        or data.get("status") not in {"queued", "requested", "waiting", "pending", "in_progress"}
    ):
        return None
    return {
        "kind": "workflow_cancel_reconcile",
        "source_issue_number": issue.get("number"),
        "source_request_id": request_id,
        "target_repository": repository,
        "run_id": run_id,
    }


def _marker_payload(comments: list[dict[str, Any]], marker: str) -> dict[str, Any] | None:
    for comment in reversed(comments):
        body = comment.get("body") or ""
        if not isinstance(body, str) or not body.startswith(marker):
            continue
        try:
            value = json.loads(body.split(marker, 1)[1].strip())
        except (ValueError, TypeError):
            continue
        if isinstance(value, dict):
            return value
    return None


def build_audit_request(source_issue_number: int, target_repository: str,
                        pull_request_number: int, merge_sha: str) -> tuple[str, str]:
    if type(source_issue_number) is not int or source_issue_number <= 0:
        raise ValueError("source issue number is invalid")
    if target_repository.count("/") != 1:
        raise ValueError("target repository is invalid")
    if type(pull_request_number) is not int or pull_request_number <= 0:
        raise ValueError("pull request number is invalid")
    if not isinstance(merge_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", merge_sha):
        raise ValueError("merge SHA is invalid")
    request_id = f"gateway-bootstrap-audit-{source_issue_number}-{pull_request_number}-{merge_sha[:12]}"
    body = REQUEST_MARKER + "\n" + json.dumps({
        "schema_version": 1,
        "request_id": request_id,
        "operation": "bootstrap.adoption",
        "target": {"repository": target_repository},
        "params": {
            "contract_version": 1,
            "operation": "repository_admin_audit",
            "merged_pr_number": pull_request_number,
            "merge_sha": merge_sha,
        },
    }, indent=2, sort_keys=True) + "\n"
    return request_id, body


def _all_pages(token: str, path: str) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for page in range(1, 11):
        separator = "&" if "?" in path else "?"
        items, _ = api(token, "GET", f"{path}{separator}per_page=100&page={page}")
        if not isinstance(items, list):
            raise ValueError("GitHub collection response is invalid")
        result.extend(item for item in items if isinstance(item, dict))
        if len(items) < 100:
            break
    return result


def _gateway_repository() -> tuple[str, str, str]:
    full_name = os.environ.get("GITHUB_REPOSITORY", "")
    if full_name.count("/") != 1:
        raise ValueError("GITHUB_REPOSITORY is invalid")
    owner, name = full_name.split("/", 1)
    return owner, name, full_name


def discover() -> dict[str, Any]:
    token = os.environ["GH_TOKEN"]
    owner, name, _ = _gateway_repository()
    issues = _all_pages(token, f"/repos/{owner}/{name}/issues?state=open&labels=gateway-awaiting-merge")
    include = []
    for issue in issues:
        if "pull_request" in issue or type(issue.get("number")) is not int:
            continue
        comments = _all_pages(token, f"/repos/{owner}/{name}/issues/{issue['number']}/comments")
        context = template_update_context(issue, comments)
        if context is not None:
            context["kind"] = "bootstrap_admin_audit"
            marker = _marker_payload(comments, AUDIT_MARKER)
            if marker is not None and marker.get("source_request_id") != context["source_request_id"]:
                marker = None
            context["needs_target_read"] = marker is None
            if marker is not None:
                audit_number = marker.get("audit_issue_number")
                audit_request_id = marker.get("audit_request_id")
                if type(audit_number) is not int or audit_number <= 0 or not isinstance(audit_request_id, str):
                    continue
                context["audit_issue_number"] = audit_number
                context["audit_request_id"] = audit_request_id
                context["merge_sha"] = marker.get("merge_sha")
        else:
            context = workflow_cancel_context(issue, comments)
            if context is None:
                continue
            context["needs_target_read"] = True
        target_owner, target_name = context["target_repository"].split("/", 1)
        context["target_owner"] = target_owner
        context["target_repository_name"] = target_name
        include.append(context)
    matrix = {"include": include}
    encoded = json.dumps(matrix, separators=(",", ":"), sort_keys=True)
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write("matrix=" + encoded + "\n")
    else:
        print("matrix=" + encoded)
    return matrix


def audit_result_summary(context: dict[str, Any], marker: dict[str, Any],
                         audit_issue_number: int, audit_request_id: str,
                         status: str, data: dict[str, Any]) -> dict[str, Any]:
    evidence = data.get("evidence")
    if not isinstance(evidence, dict):
        evidence = {}
    return {
        "source_request_id": context["source_request_id"],
        "audit_request_id": audit_request_id,
        "audit_issue_number": audit_issue_number,
        "target_repository": context["target_repository"],
        "pull_request_number": context["pull_request_number"],
        "merge_sha": marker["merge_sha"],
        "status": status,
        "audit_status": data.get("audit_status"),
        "reason": data.get("reason"),
        "administration_status": data.get("administration_status"),
        "desired": data.get("desired"),
        "comparison": data.get("comparison"),
        "evidence": evidence,
        "gateway_sha": data.get("gateway_sha") or evidence.get("gateway_sha"),
        "mutation_performed": data.get("mutation_performed", False),
        "gh024_requested": data.get("gh024_requested", False),
    }


def _post_merge_audit_result(token: str, owner: str, name: str, issue_number: int,
                             comments: list[dict[str, Any]], context: dict[str, Any],
                             marker: dict[str, Any]) -> None:
    audit_issue_number = marker["audit_issue_number"]
    audit_request_id = marker["audit_request_id"]
    audit_issue, _ = api(token, "GET", f"/repos/{owner}/{name}/issues/{audit_issue_number}")
    if not isinstance(audit_issue, dict) or "pull_request" in audit_issue:
        return
    audit_comments = _all_pages(token, f"/repos/{owner}/{name}/issues/{audit_issue_number}/comments")
    matches = matching_results(audit_comments, audit_request_id)
    if not matches:
        return
    result = matches[-1][1]
    payload = result.get("payload")
    data = payload.get("data") if isinstance(payload, dict) else None
    if result.get("status") != "ok" or not isinstance(payload, dict) or payload.get("operation") != "bootstrap.adoption":
        return
    if not isinstance(data, dict) or data.get("mode") != "repository_admin_audit":
        return
    status = data.get("status")
    if status not in FINAL_AUDIT_STATUSES:
        return
    existing_result_marker = _marker_payload(comments, AUDIT_RESULT_MARKER)
    if not isinstance(existing_result_marker, dict) or existing_result_marker.get("audit_request_id") != audit_request_id:
        summary = audit_result_summary(
            context, marker, audit_issue_number, audit_request_id, status, data
        )
        message = AUDIT_RESULT_MARKER + "\n" + json.dumps(summary, indent=2, sort_keys=True)
        if status == "MATCH":
            message += "\n\nPost-merge repository-administration audit returned MATCH. The exact merged PR and administrative state were read back; the source request is complete."
        else:
            message += "\n\nPost-merge repository-administration audit returned " + str(status) + ". No repository settings were changed. The source request remains open for explicit administrative follow-up."
        api(token, "POST", f"/repos/{owner}/{name}/issues/{issue_number}/comments", {"body": message})
    if status == "MATCH":
        api(token, "PATCH", f"/repos/{owner}/{name}/issues/{issue_number}",
            {"state": "closed", "state_reason": "completed"})
        try:
            api(token, "DELETE", f"/repos/{owner}/{name}/issues/{issue_number}/labels/gateway-awaiting-merge")
        except QueueAPIError as exc:
            if exc.status != 404:
                raise
    else:
        try:
            api(token, "POST", f"/repos/{owner}/{name}/labels", {
                "name": "gateway-manual-review", "color": "d93f0b",
                "description": "Gateway request requires operator review; automatic replay is disabled"})
        except QueueAPIError as exc:
            if exc.status != 422:
                raise
        api(token, "POST", f"/repos/{owner}/{name}/issues/{issue_number}/labels",
            {"labels": ["gateway-manual-review"]})
        try:
            api(token, "DELETE", f"/repos/{owner}/{name}/issues/{issue_number}/labels/gateway-awaiting-merge")
        except QueueAPIError as exc:
            if exc.status != 404:
                raise


def _reconcile_workflow_cancellation(token: str, owner: str, name: str, issue_number: int,
                                     comments: list[dict[str, Any]], context: dict[str, Any]) -> None:
    target_token = os.environ.get("TARGET_TOKEN", "")
    if not target_token:
        raise ValueError("exact target actions:read token is required")
    target = context["target_repository"]
    run_id = context["run_id"]
    run, _ = api(target_token, "GET", f"/repos/{target}/actions/runs/{run_id}")
    repository = run.get("repository") if isinstance(run, dict) else None
    if (
        not isinstance(run, dict)
        or run.get("id") != run_id
        or not isinstance(repository, dict)
        or str(repository.get("full_name") or "").casefold() != target.casefold()
    ):
        print("Exact target workflow run could not be verified; cancellation request remains in manual review.")
        return
    if run.get("status") != "completed":
        print(f"Target workflow run {run_id} remains {run.get('status')}; cancellation reconciliation will retry later.")
        return
    conclusion = run.get("conclusion") or "unknown"
    existing = _marker_payload(comments, CANCEL_RESULT_MARKER)
    if not isinstance(existing, dict) or existing.get("source_request_id") != context["source_request_id"]:
        summary = {
            "source_request_id": context["source_request_id"],
            "target_repository": target,
            "run_id": run_id,
            "status": "completed",
            "conclusion": conclusion,
            "html_url": run.get("html_url"),
        }
        message = CANCEL_RESULT_MARKER + "\n" + json.dumps(summary, indent=2, sort_keys=True)
        if conclusion == "cancelled":
            message += "\n\nIndependent read-back confirms the exact target workflow run reached completed / cancelled. No replay was submitted."
        else:
            message += "\n\nThe exact target workflow run completed with conclusion " + str(conclusion) + "; no active run remains and no cancellation replay was submitted."
        api(token, "POST", f"/repos/{owner}/{name}/issues/{issue_number}/comments", {"body": message})
    api(token, "PATCH", f"/repos/{owner}/{name}/issues/{issue_number}",
        {"state": "closed", "state_reason": "completed"})
    try:
        api(token, "DELETE", f"/repos/{owner}/{name}/issues/{issue_number}/labels/gateway-manual-review")
    except QueueAPIError as exc:
        if exc.status != 404:
            raise


def reconcile() -> None:
    token = os.environ["GH_TOKEN"]
    owner, name, _ = _gateway_repository()
    issue_number = int(os.environ["SOURCE_ISSUE_NUMBER"])
    issue, _ = api(token, "GET", f"/repos/{owner}/{name}/issues/{issue_number}")
    if not isinstance(issue, dict) or "pull_request" in issue or issue.get("state") != "open":
        return
    comments = _all_pages(token, f"/repos/{owner}/{name}/issues/{issue_number}/comments")
    context = template_update_context(issue, comments)
    if context is None:
        cancel_context = workflow_cancel_context(issue, comments)
        if cancel_context is not None:
            _reconcile_workflow_cancellation(token, owner, name, issue_number, comments, cancel_context)
        return
    marker = _marker_payload(comments, AUDIT_MARKER)
    if marker is not None:
        if (
            marker.get("source_request_id") != context["source_request_id"]
            or marker.get("target_repository") != context["target_repository"]
            or marker.get("pull_request_number") != context["pull_request_number"]
            or not isinstance(marker.get("merge_sha"), str)
            or not re.fullmatch(r"[0-9a-f]{40}", marker["merge_sha"])
        ):
            print("Post-merge audit marker does not match the exact source request; no follow-up mutation performed.")
            return
        _post_merge_audit_result(token, owner, name, issue_number, comments, context, marker)
        return
    target_token = os.environ.get("TARGET_TOKEN", "")
    if not target_token:
        raise ValueError("target read token is required before merge")
    target = context["target_repository"]
    pull, _ = api(target_token, "GET", f"/repos/{target}/pulls/{context['pull_request_number']}")
    if (
        not isinstance(pull, dict)
        or pull.get("state") != "closed"
        or pull.get("merged") is not True
        or not isinstance(pull.get("merge_commit_sha"), str)
        or not re.fullmatch(r"[0-9a-f]{40}", pull["merge_commit_sha"])
    ):
        print("Bootstrap Template Update PR is not merged yet; source request remains in awaiting-merge.")
        return
    base_repo = pull.get("base", {}).get("repo", {}) if isinstance(pull.get("base"), dict) else {}
    head_repo = pull.get("head", {}).get("repo", {}) if isinstance(pull.get("head"), dict) else {}
    if (
        str(base_repo.get("full_name") or "").casefold() != target.casefold()
        or str(head_repo.get("full_name") or "").casefold() != target.casefold()
    ):
        print("Merged PR repository binding does not match the exact target; no audit request was created.")
        return
    merge_sha = pull["merge_commit_sha"]
    audit_request_id, audit_body = build_audit_request(
        issue_number, target, context["pull_request_number"], merge_sha
    )
    query = urllib.parse.quote(f"repo:{owner}/{name} is:issue {audit_request_id}", safe=":+")
    search, _ = api(token, "GET", f"/search/issues?q={query}")
    found = []
    if isinstance(search, dict):
        found = [item for item in search.get("items", []) if isinstance(item, dict) and "pull_request" not in item]
    if len(found) > 1:
        raise ValueError("duplicate post-merge audit request identities were found")
    if found:
        audit_issue_number = found[0].get("number")
        audit_issue, _ = api(token, "GET", f"/repos/{owner}/{name}/issues/{audit_issue_number}")
        existing = parse_request_body(audit_issue.get("body") if isinstance(audit_issue, dict) else None)
        expected_params = {
            "contract_version": 1,
            "operation": "repository_admin_audit",
            "merged_pr_number": context["pull_request_number"],
            "merge_sha": merge_sha,
        }
        if (
            not isinstance(existing, dict)
            or existing.get("request_id") != audit_request_id
            or existing.get("operation") != "bootstrap.adoption"
            or (existing.get("target") or {}).get("repository") != target
            or existing.get("params") != expected_params
        ):
            raise ValueError("existing audit request identity or exact merge binding does not match")
    else:
        created, _ = api(token, "POST", f"/repos/{owner}/{name}/issues", {
            "title": f"[Gateway Request] post-merge repository administration audit for {target} PR #{context['pull_request_number']}",
            "body": audit_body,
            "labels": ["gateway-request"],
        })
        audit_issue_number = created.get("number") if isinstance(created, dict) else None
    if type(audit_issue_number) is not int or audit_issue_number <= 0:
        raise ValueError("audit request Issue creation did not return an Issue number")
    marker_payload = {
        "source_request_id": context["source_request_id"],
        "audit_request_id": audit_request_id,
        "audit_issue_number": audit_issue_number,
        "target_repository": target,
        "pull_request_number": context["pull_request_number"],
        "merge_sha": merge_sha,
    }
    api(token, "POST", f"/repos/{owner}/{name}/issues/{issue_number}/comments", {
        "body": AUDIT_MARKER + "\n" + json.dumps(marker_payload, indent=2, sort_keys=True)
    })
    print(f"Created or reused exact post-merge audit request #{audit_issue_number} for {target} PR #{context['pull_request_number']}.")


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in {"discover", "reconcile"}:
        raise SystemExit("usage: reconcile_bootstrap_post_merge_audit.py discover|reconcile")
    if sys.argv[1] == "discover":
        discover()
    else:
        reconcile()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
