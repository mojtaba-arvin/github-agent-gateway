"""Observe target workflow runs using one short-lived, repository-scoped Actions-read token."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = next(
    (parent for parent in Path(__file__).resolve().parents
     if (parent / "gateway" / "mutation_lifecycle.py").is_file()),
    Path(__file__).resolve().parents[1],
)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from typing import Any

from gateway.api_usage import ApiUsageCollector, capture_api_usage, record_api_request
from gateway.api_cli import write_usage_artifact
from gateway.result_rendering import extract_result_json, render_result_json

from gateway.mutation_lifecycle import (
    begin_mutation, finish_mutation, mutation_evidence_scope,
    mutation_evidence_summary, record_readback,
)

MUTATION_EVIDENCE: list[dict[str, Any]] = []

API = "https://api.github.com"
BOT_LOGIN = "github-actions[bot]"
BOT_ID = 41898282
RESULT_BOT_LOGIN = "mojtaba-repository-automation[bot]"
RESULT_BOT_ID = 365439602
RESULT_BOT_IDENTITIES = {
    (RESULT_BOT_LOGIN, RESULT_BOT_ID),
    ("github-actions[bot]", 41898282),
}
MARKER = "gateway-target-run:v1"
REQUEST_MARKER = "gateway-request:v1"
MAX_PAGES = 10
MAX_RECORDS = 200
MAX_GRAPHQL_COMMENT_BATCH = 5
HEX_SHA = re.compile(r"[0-9a-f]{40}")
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
WORKFLOW_PATH = re.compile(r"\.github/workflows/[A-Za-z0-9._/-]+\.ya?ml")


class APIError(RuntimeError):
    def __init__(self, status: int):
        self.status = status
        super().__init__(f"GitHub API returned HTTP {status}")


def request(token: str, method: str, path: str, payload: Any = None, *, readback_of: str | None = None) -> tuple[Any, dict[str, str]]:
    if not token or not path.startswith("/") or path.startswith("//") or ".." in path.split("/"):
        raise ValueError("invalid GitHub API request")
    data = None if payload is None else json.dumps(payload, separators=(",", ":")).encode("utf-8")
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + token,
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "github-agent-gateway-target-observer",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(API + path, data=data, method=method, headers=headers)
    started = time.monotonic()
    with mutation_evidence_scope(MUTATION_EVIDENCE, client_family="target_observer"):
        mutation = begin_mutation(method, path, payload, client_family="target_observer")
        try:
            with urllib.request.urlopen(req, timeout=20) as response:
                raw = response.read(1_000_001)
                elapsed = int((time.monotonic() - started) * 1000)
                record_api_request(credential_kind="installation", api_family="rest", method=method,
                                   endpoint=path, status_code=response.status, elapsed_ms=elapsed,
                                   headers=response.headers)
                if len(raw) > 1_000_000:
                    finish_mutation(mutation, status=response.status, response=raw, elapsed_ms=elapsed,
                                    response_unreadable=True)
                    raise ValueError("GitHub API response exceeded safety limit")
                finish_mutation(mutation, status=response.status, response=raw, elapsed_ms=elapsed)
                if mutation is None:
                    record_readback(method, path, status=response.status, response=raw, related_to=readback_of)
                return (json.loads(raw.decode("utf-8")) if raw else None), {
                    key.lower(): value for key, value in response.headers.items()
                }
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            elapsed = int((time.monotonic() - started) * 1000)
            record_api_request(credential_kind="installation", api_family="rest", method=method,
                               endpoint=path, status_code=exc.code, elapsed_ms=elapsed, headers=exc.headers)
            finish_mutation(mutation, status=exc.code, response=raw, elapsed_ms=elapsed, error=exc)
            if mutation is None:
                record_readback(method, path, status=exc.code, response=raw, error=exc, related_to=readback_of)
            raise APIError(exc.code) from exc
        except urllib.error.URLError as exc:
            elapsed = int((time.monotonic() - started) * 1000)
            record_api_request(credential_kind="installation", api_family="rest", method=method,
                               endpoint=path, status_code=None, elapsed_ms=elapsed)
            finish_mutation(mutation, status=None, response=None, elapsed_ms=elapsed, error=exc)
            if mutation is None:
                record_readback(method, path, status=None, error=exc, related_to=readback_of)
            raise RuntimeError("GitHub API transport failed") from exc


def pagination_path_is_allowed(next_url: str, original_path: str, expected_repository_id: int | None) -> bool:
    parsed = urllib.parse.urlparse(next_url)
    if parsed.scheme != "https" or parsed.netloc != "api.github.com":
        return False
    original = urllib.parse.urlparse(original_path).path
    parts = original.split("/")
    if len(parts) < 5 or parts[1] != "repos" or not parts[2] or not parts[3]:
        return False
    repo_prefix = f"/repos/{parts[2]}/{parts[3]}"
    suffix = original[len(repo_prefix):]
    if not suffix.startswith("/"):
        return False
    if parsed.path == original:
        return True
    if type(expected_repository_id) is int and expected_repository_id > 0:
        return parsed.path == f"/repositories/{expected_repository_id}{suffix}"
    return False


def gateway_repository_identity(token: str, gateway_repository: str) -> tuple[str, str, int]:
    if not REPOSITORY.fullmatch(gateway_repository):
        raise ValueError("Gateway repository identity is invalid")
    owner, name = gateway_repository.split("/", 1)
    repository, _ = request(token, "GET", f"/repos/{owner}/{name}")
    repository_id = repository.get("id") if isinstance(repository, dict) else None
    if (
        not isinstance(repository, dict)
        or str(repository.get("full_name", "")).casefold() != gateway_repository.casefold()
        or type(repository_id) is not int
        or repository_id <= 0
    ):
        raise ValueError("Gateway repository identity could not be verified")
    return owner, name, repository_id


def paginate(
    token: str,
    path: str,
    expected_path: str,
    expected_repository_id: int | None = None,
    *,
    max_items: int | None = None,
) -> list[dict[str, Any]]:
    if max_items is not None and max_items <= 0:
        return []
    items: list[dict[str, Any]] = []
    current = path
    for _ in range(MAX_PAGES):
        page, headers = request(token, "GET", current)
        if not isinstance(page, list):
            raise ValueError("GitHub API collection has an invalid shape")
        items.extend(item for item in page if isinstance(item, dict))
        if max_items is not None and len(items) >= max_items:
            return items[:max_items]
        link = headers.get("link", "")
        match = re.search(r'<([^>]+)>;\s*rel="next"', link)
        if not match:
            return items
        next_url = match.group(1)
        if not pagination_path_is_allowed(next_url, expected_path, expected_repository_id):
            raise ValueError("GitHub pagination escaped the exact repository identity or endpoint")
        parsed = urllib.parse.urlparse(next_url)
        current = parsed.path + (("?" + parsed.query) if parsed.query else "")
    raise ValueError("GitHub pagination exceeded the bounded page count")




def graphql_comment_batch(
    token: str, owner: str, name: str, issues: list[dict[str, Any]]
) -> dict[int, tuple[list[dict[str, Any]], bool]]:
    """Read recent comments for up to five exact Issues in one bounded GraphQL query."""
    if (not issues or len(issues) > MAX_GRAPHQL_COMMENT_BATCH
            or any(type(item.get("number")) is not int or item["number"] <= 0 for item in issues)):
        raise ValueError("GraphQL comment batch is outside its bounded Issue contract")
    variables: dict[str, Any] = {"owner": owner, "name": name}
    selections = []
    for index, issue in enumerate(issues):
        variable = f"n{index}"
        variables[variable] = issue["number"]
        selections.append(
            f"issue_{index}: issue(number: $" + variable + ") { comments(last: 50) { "
            "nodes { databaseId body createdAt url author { login ... on Bot { databaseId } ... on User { databaseId } } } "
            "pageInfo { hasPreviousPage } } }"
        )
    declarations = ", ".join(f"$n{index}: Int!" for index in range(len(issues)))
    query = (
        f"query($owner: String!, $name: String!, {declarations}) {{ "
        "repository(owner: $owner, name: $name) { " + " ".join(selections) +
        " } rateLimit { cost remaining } }"
    )
    payload = json.dumps({"query": query, "variables": variables}, separators=(",", ":")).encode()
    request = urllib.request.Request(
        API + "/graphql",
        data=payload,
        method="POST",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "github-agent-gateway-target-observer",
        },
    )
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read(1_000_001)
            elapsed = int((time.monotonic() - started) * 1000)
            if len(raw) > 1_000_000:
                record_api_request(
                    credential_kind="installation", api_family="graphql", method="POST",
                    endpoint="/graphql", status_code=response.status, elapsed_ms=elapsed,
                    headers=response.headers,
                )
                raise ValueError("GraphQL comment response exceeded safety limit")
            try:
                document = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                record_api_request(
                    credential_kind="installation", api_family="graphql", method="POST",
                    endpoint="/graphql", status_code=response.status, elapsed_ms=elapsed,
                    headers=response.headers,
                )
                raise ValueError("GraphQL comment response was not valid JSON")
            data = document.get("data") if isinstance(document, dict) else None
            rate_limit = data.get("rateLimit") if isinstance(data, dict) else None
            cost = rate_limit.get("cost") if isinstance(rate_limit, dict) else None
            record_api_request(
                credential_kind="installation", api_family="graphql", method="POST",
                endpoint="/graphql", status_code=response.status, elapsed_ms=elapsed,
                headers=response.headers, rate_limit_cost=cost if type(cost) is int else None,
            )
    except urllib.error.HTTPError as exc:
        elapsed = int((time.monotonic() - started) * 1000)
        record_api_request(
            credential_kind="installation", api_family="graphql", method="POST",
            endpoint="/graphql", status_code=exc.code, elapsed_ms=elapsed, headers=exc.headers,
        )
        raise APIError(exc.code) from exc
    except urllib.error.URLError as exc:
        elapsed = int((time.monotonic() - started) * 1000)
        record_api_request(
            credential_kind="installation", api_family="graphql", method="POST",
            endpoint="/graphql", status_code=None, elapsed_ms=elapsed,
        )
        raise RuntimeError("GraphQL comment transport failed") from exc
    if not isinstance(document, dict) or document.get("errors"):
        raise ValueError("GraphQL comment batch was incomplete")
    data = document.get("data")
    repository = data.get("repository") if isinstance(data, dict) else None
    if not isinstance(repository, dict):
        raise ValueError("GraphQL comment batch did not return the exact repository")
    result: dict[int, tuple[list[dict[str, Any]], bool]] = {}
    for index, issue in enumerate(issues):
        node = repository.get(f"issue_{index}")
        connection = node.get("comments") if isinstance(node, dict) else None
        page_info = connection.get("pageInfo") if isinstance(connection, dict) else None
        nodes = connection.get("nodes") if isinstance(connection, dict) else None
        if (not isinstance(nodes, list) or len(nodes) > 50
                or not isinstance(page_info, dict) or type(page_info.get("hasPreviousPage")) is not bool):
            raise ValueError("GraphQL comment connection is incomplete")
        comments = []
        for item in nodes:
            if (not isinstance(item, dict) or type(item.get("databaseId")) is not int
                    or not isinstance(item.get("body"), str)):
                raise ValueError("GraphQL comment identity or body is incomplete")
            author = item.get("author") if isinstance(item.get("author"), dict) else {}
            login = author.get("login")
            if login == "github-actions":
                login = BOT_LOGIN
            elif login == "mojtaba-repository-automation":
                login = RESULT_BOT_LOGIN
            author_id = author.get("databaseId")
            user = {"login": login, "id": author_id if type(author_id) is int else None} if isinstance(login, str) else None
            comments.append({
                "id": item["databaseId"],
                "body": item["body"],
                "created_at": item.get("createdAt", ""),
                "html_url": item.get("url", ""),
                "user": user,
            })
        result[issue["number"]] = (comments, page_info["hasPreviousPage"])
    return result


def load_issue_comments(
    token: str, owner: str, name: str, repository: str, repository_id: int,
    issues: list[dict[str, Any]],
) -> dict[int, list[dict[str, Any]]]:
    """Use complete recent GraphQL windows; REST remains the complete-history fallback."""
    result: dict[int, list[dict[str, Any]]] = {}
    for offset in range(0, len(issues), MAX_GRAPHQL_COMMENT_BATCH):
        batch = issues[offset:offset + MAX_GRAPHQL_COMMENT_BATCH]
        try:
            windows = graphql_comment_batch(token, owner, name, batch)
        except Exception:
            windows = {}
        for issue in batch:
            number = issue["number"]
            window = windows.get(number)
            if window is not None and not window[1]:
                comments = window[0]
                unverifiable_bot_marker = any(
                    isinstance(comment.get("body"), str)
                    and (comment["body"].startswith(MARKER + "\n")
                         or comment["body"].startswith("gateway-result:v1\n"))
                    and type((comment.get("user") or {}).get("id")) is not int
                    for comment in comments
                )
                if not unverifiable_bot_marker:
                    result[number] = comments
                    continue
            result[number] = paginate(
                token, f"/repos/{owner}/{name}/issues/{number}/comments?per_page=100",
                f"/repos/{owner}/{name}/issues/{number}/comments", repository_id,
            )
    return result

def parse_json_marker(body: Any, prefix: str) -> dict[str, Any] | None:
    if not isinstance(body, str) or not body.startswith(prefix + "\n"):
        return None
    try:
        value = json.loads(body.split("\n", 1)[1])
    except (IndexError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def validate_unconfirmed_cancel_result(
    issue: dict[str, Any], comment: dict[str, Any], gateway_repository: str
) -> dict[str, Any] | None:
    """Authenticate an unconfirmed workflow-cancel result for read-only reconciliation."""
    author = comment.get("user") or {}
    if author.get("login") != RESULT_BOT_LOGIN or author.get("id") != RESULT_BOT_ID:
        return None
    body = comment.get("body")
    if not isinstance(body, str) or not body.startswith("gateway-result:v1\n"):
        return None
    header, separator, rendered = body.partition("\n\nJSON result:\n")
    if not separator:
        return None
    metadata: dict[str, str] = {}
    for line in header.splitlines()[1:]:
        key, sep, value = line.partition(": ")
        if sep:
            metadata[key] = value
    result = extract_result_json(body)
    if result is None:
        return None
    if not isinstance(result, dict) or result.get("status") != "result_unconfirmed" or result.get("operation") != "workflow.run.cancel":
        return None
    issue_author = issue.get("user") or {}
    issue_body = issue.get("body")
    if (not isinstance(issue_body, str) or not issue_body.startswith(REQUEST_MARKER + "\n")
            or issue_author.get("type") != "User" or type(issue_author.get("id")) is not int):
        return None
    try:
        envelope = json.loads(issue_body.split("\n", 1)[1])
    except (IndexError, json.JSONDecodeError):
        return None
    if not isinstance(envelope, dict) or envelope.get("operation") != "workflow.run.cancel":
        return None
    request_id = envelope.get("request_id")
    target = envelope.get("target")
    params = envelope.get("params")
    requested_run_id = params.get("run_id") if isinstance(params, dict) else None
    repository = target.get("repository") if isinstance(target, dict) else None
    request_digest = hashlib.sha256(issue_body.encode("utf-8")).hexdigest()
    actor_id = issue_author["id"]
    if (not isinstance(request_id, str) or not isinstance(repository, str) or not REPOSITORY.fullmatch(repository)
            or metadata.get("Request") != request_id
            or metadata.get("Request digest") != request_digest
            or metadata.get("Target repository") != repository
            or metadata.get("Actor ID") != str(actor_id)
            or result.get("request_id") != request_id
            or result.get("repository") not in {None, repository}):
        return None
    labels = {item.get("name") for item in (issue.get("labels") or []) if isinstance(item, dict)}
    if issue.get("state") not in {"open", "closed"} or "gateway-manual-review" not in labels:
        return None
    data = result.get("data")
    if not isinstance(data, dict):
        return None
    run_id = data.get("run_id")
    workflow_id = data.get("workflow_id")
    workflow_path = data.get("workflow_path")
    head_sha = data.get("head_sha")
    head_branch = data.get("head_branch")
    run_url = data.get("run_url")
    target_ref = data.get("target_ref")
    if (type(run_id) is not int or run_id <= 0 or requested_run_id != run_id
            or type(workflow_id) is not int or workflow_id <= 0
            or data.get("repository") != repository
            or not isinstance(workflow_path, str) or not WORKFLOW_PATH.fullmatch(workflow_path)
            or not isinstance(head_sha, str) or not HEX_SHA.fullmatch(head_sha)
            or not isinstance(head_branch, str) or not head_branch
            or not isinstance(target_ref, str) or not target_ref
            or run_url != f"https://github.com/{repository}/actions/runs/{run_id}"):
        return None
    return {
        "reconcile_kind": "unconfirmed_cancel",
        "issue_number": issue.get("number"),
        "comment_id": comment.get("id"),
        "request_id": request_id,
        "request_digest": request_digest,
        "actor_id": actor_id,
        "repository": repository,
        "run_id": run_id,
        "workflow_id": workflow_id,
        "workflow_path": workflow_path,
        "head_sha": head_sha,
        "head_branch": head_branch,
        "target_ref": target_ref,
        "run_url": run_url,
        "observed_at": str(comment.get("created_at") or ""),
    }


def validate_marker(issue: dict[str, Any], comment: dict[str, Any], gateway_repository: str) -> dict[str, Any] | None:
    author = comment.get("user") or {}
    if author.get("login") != BOT_LOGIN or author.get("id") != BOT_ID:
        return None
    marker = parse_json_marker(comment.get("body"), MARKER)
    if not marker or marker.get("schema_version") != 1:
        return None
    issue_author = issue.get("user") or {}
    body = issue.get("body")
    if not isinstance(body, str) or not body.startswith(REQUEST_MARKER + "\n"):
        return None
    try:
        envelope = json.loads(body.split("\n", 1)[1])
    except (IndexError, json.JSONDecodeError):
        return None
    if not isinstance(envelope, dict):
        return None
    request_id = envelope.get("request_id")
    target = envelope.get("target")
    repository = target.get("repository") if isinstance(target, dict) else None
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    actor_id = issue_author.get("id")
    if (envelope.get("operation") != "workflow.dispatch"
            or issue_author.get("type") != "User"
            or not isinstance(request_id, str) or not isinstance(repository, str)
            or not REPOSITORY.fullmatch(repository)
            or marker.get("request_id") != request_id
            or marker.get("request_digest") != digest
            or marker.get("repository") != repository
            or type(actor_id) is not int or marker.get("actor_id") != actor_id):
        return None
    workflow_id = marker.get("workflow_id")
    run_id = marker.get("run_id")
    workflow_path = marker.get("workflow_path")
    head_sha = marker.get("head_sha")
    head_branch = marker.get("head_branch")
    target_ref = marker.get("target_ref")
    run_url = marker.get("run_url")
    if (type(workflow_id) is not int or workflow_id <= 0
            or type(run_id) is not int or run_id <= 0
            or not isinstance(workflow_path, str) or not WORKFLOW_PATH.fullmatch(workflow_path)
            or ".." in workflow_path.split("/") or "//" in workflow_path
            or not isinstance(head_sha, str) or not HEX_SHA.fullmatch(head_sha)
            or not isinstance(head_branch, str) or not head_branch
            or not isinstance(target_ref, str) or not target_ref
            or run_url != f"https://github.com/{repository}/actions/runs/{run_id}"):
        return None
    status = marker.get("status")
    if status not in {"dispatching", "target_queued", "target_running", "target_unavailable", "target_succeeded", "target_failed", "target_cancelled"}:
        return None
    return {
        "issue_number": issue.get("number"),
        "comment_id": comment.get("id"),
        "request_id": request_id,
        "request_digest": digest,
        "actor_id": actor_id,
        "repository": repository,
        "workflow_id": workflow_id,
        "workflow_path": workflow_path,
        "run_id": run_id,
        "run_url": run_url,
        "head_sha": head_sha,
        "head_branch": head_branch,
        "target_ref": target_ref,
        "status": status,
        "observed_at": marker.get("observed_at", ""),
    }


def load_record(token: str, gateway_repository: str, record: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    if not isinstance(record, dict):
        raise ValueError("target observation record is invalid")
    issue_number = record.get("issue_number")
    comment_id = record.get("comment_id")
    if type(issue_number) is not int or issue_number <= 0 or type(comment_id) is not int or comment_id <= 0:
        raise ValueError("target observation record lacks source identities")
    owner, name = gateway_repository.split("/", 1)
    issue, _ = request(token, "GET", f"/repos/{owner}/{name}/issues/{issue_number}")
    comment, _ = request(token, "GET", f"/repos/{owner}/{name}/issues/comments/{comment_id}")
    validated = validate_marker(issue, comment, gateway_repository)
    if validated is None:
        raise ValueError("source Issue or target marker failed authenticated revalidation")
    for key, value in validated.items():
        if key in record and record[key] != value:
            raise ValueError("target observation record changed after discovery")
    return issue, comment, validated


def load_unconfirmed_cancel_record(
    token: str, gateway_repository: str, record: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    issue_number = record.get("issue_number")
    comment_id = record.get("comment_id")
    if type(issue_number) is not int or issue_number <= 0 or type(comment_id) is not int or comment_id <= 0:
        raise ValueError("unconfirmed cancellation record lacks source identities")
    owner, name = gateway_repository.split("/", 1)
    issue, _ = request(token, "GET", f"/repos/{owner}/{name}/issues/{issue_number}")
    comment, _ = request(token, "GET", f"/repos/{owner}/{name}/issues/comments/{comment_id}")
    validated = validate_unconfirmed_cancel_result(issue, comment, gateway_repository)
    if validated is None:
        raise ValueError("unconfirmed cancellation result failed authenticated revalidation")
    for key, value in validated.items():
        if key in record and record[key] != value:
            raise ValueError("unconfirmed cancellation record changed after discovery")
    return issue, comment, validated


def has_terminal_non_dispatch_queue_result(issue: dict[str, Any], comments: list[dict[str, Any]]) -> bool:
    """Prove that a target-run label is stale when the trusted queue ended without dispatch."""
    body = issue.get("body")
    author = issue.get("user") or {}
    if (not isinstance(body, str) or not body.startswith(REQUEST_MARKER + "\n")
            or author.get("type") != "User" or type(author.get("id")) is not int):
        return False
    try:
        envelope = json.loads(body.split("\n", 1)[1])
    except (IndexError, json.JSONDecodeError):
        return False
    target = envelope.get("target") if isinstance(envelope, dict) else None
    repository = target.get("repository") if isinstance(target, dict) else None
    request_id = envelope.get("request_id") if isinstance(envelope, dict) else None
    if (not isinstance(request_id, str) or not request_id
            or not isinstance(repository, str) or not REPOSITORY.fullmatch(repository)):
        return False
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    for comment in comments:
        comment_author = comment.get("user") or {}
        if comment_author.get("login") != BOT_LOGIN or comment_author.get("id") != BOT_ID:
            continue
        marker = parse_json_marker(comment.get("body"), "gateway-queue:v1")
        if not marker:
            continue
        if (marker.get("request_id") != request_id
                or marker.get("request_digest") != digest
                or str(marker.get("actor_id")) != str(author["id"])
                or marker.get("repository") != repository
                or marker.get("status") not in {"completed", "failed"}
                or marker.get("terminal_status") not in {"ok", "error", "failed"}
                or not marker.get("terminal_result_comment_id")):
            continue
        return True
    return False


def untrusted_target_requires_review(issue: dict[str, Any], now: datetime | None = None) -> bool:
    """Only age an uncorrelated target tracker into manual review; never infer its outcome."""
    labels = {
        item.get("name") for item in (issue.get("labels") or [])
        if isinstance(item, dict)
    }
    created_at = issue.get("created_at")
    if "gateway-target-run" not in labels or not isinstance(created_at, str):
        return False
    try:
        created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    return (current - created).total_seconds() >= 3600


def load_untrusted_target_issue(token: str, gateway_repository: str, issue_number: int) -> tuple[dict[str, Any], str]:
    """Revalidate an uncorrelated tracker and distinguish stale labels from missing dispatch evidence."""
    if type(issue_number) is not int or issue_number <= 0:
        raise ValueError("untrusted target tracker Issue number is invalid")
    owner, name, repository_id = gateway_repository_identity(token, gateway_repository)
    issue, _ = request(token, "GET", f"/repos/{owner}/{name}/issues/{issue_number}")
    if not isinstance(issue, dict) or issue.get("number") != issue_number:
        raise ValueError("untrusted target tracker Issue could not be revalidated")
    comments = paginate(
        token,
        f"/repos/{owner}/{name}/issues/{issue_number}/comments?per_page=100",
        f"/repos/{owner}/{name}/issues/{issue_number}/comments",
        repository_id,
    )
    trusted = [
        validate_marker(issue, comment, gateway_repository)
        for comment in comments
    ]
    if sum(record is not None for record in trusted) == 1:
        raise ValueError("a unique trusted target marker appeared; use the authenticated observer path")
    if has_terminal_non_dispatch_queue_result(issue, comments):
        return issue, "stale_index"
    if untrusted_target_requires_review(issue):
        return issue, "manual_review"
    raise ValueError("uncorrelated target tracker is not eligible for reconciliation")


def is_unconfirmed_cancel_candidate(issue: dict[str, Any]) -> bool:
    """Cheaply select manual-review issues whose authenticated request could be a cancel result."""
    body = issue.get("body")
    if not isinstance(body, str) or not body.startswith(REQUEST_MARKER + "\n"):
        return False
    try:
        envelope = json.loads(body.split("\n", 1)[1])
    except (IndexError, json.JSONDecodeError):
        return False
    return isinstance(envelope, dict) and envelope.get("operation") == "workflow.run.cancel"


def discover(token: str, gateway_repository: str) -> list[dict[str, Any]]:
    owner, name, repository_id = gateway_repository_identity(token, gateway_repository)
    issues_path = f"/repos/{owner}/{name}/issues?state=all&labels=gateway-target-run&sort=created&direction=asc&per_page=100"
    issues = paginate(token, issues_path, f"/repos/{owner}/{name}/issues", repository_id, max_items=MAX_RECORDS)
    candidates: list[dict[str, Any]] = []
    target_issues = [
        issue for issue in issues
        if "pull_request" not in issue and type(issue.get("number")) is int
    ]
    target_comments = load_issue_comments(token, owner, name, gateway_repository, repository_id, target_issues)
    for issue in target_issues:
        comments = target_comments.get(issue["number"], [])
        matches = []
        for comment in comments:
            record = validate_marker(issue, comment, gateway_repository)
            if record:
                record["comment_id"] = comment.get("id")
                matches.append(record)
        if len(matches) != 1:
            if has_terminal_non_dispatch_queue_result(issue, comments):
                candidates.append({
                    "issue_number": issue["number"],
                    "untrusted": True,
                    "disposition": "stale_index",
                    "observed_at": str(issue.get("created_at") or ""),
                })
            elif untrusted_target_requires_review(issue):
                candidates.append({
                    "issue_number": issue["number"],
                    "untrusted": True,
                    "disposition": "manual_review",
                    "observed_at": str(issue.get("created_at") or ""),
                })
            continue
        record = matches[0]
        # Terminal records remain discoverable until their tracker Issue labels/state
        # are reconciled. This makes cleanup retryable after a partial API failure.
        candidates.append(record)
    manual_path = f"/repos/{owner}/{name}/issues?state=all&labels=gateway-manual-review&sort=created&direction=asc&per_page=100"
    manual_issues = paginate(token, manual_path, f"/repos/{owner}/{name}/issues", repository_id, max_items=max(0, MAX_RECORDS - len(candidates)))
    already = {item.get("issue_number") for item in candidates}
    manual_candidates = [
        issue for issue in manual_issues
        if "pull_request" not in issue and type(issue.get("number")) is int
        and issue["number"] not in already
    ]
    # Only workflow.run.cancel requests can pass validate_unconfirmed_cancel_result().
    # Filter by the immutable request envelope before fetching comments; keep closed
    # issues eligible because an unconfirmed cancellation may need reconciliation.
    cancel_candidates = [
        issue for issue in manual_candidates
        if is_unconfirmed_cancel_candidate(issue)
    ]
    manual_comments = load_issue_comments(token, owner, name, gateway_repository, repository_id, cancel_candidates)
    for issue in cancel_candidates:
        comments = manual_comments.get(issue["number"], [])
        matches = []
        for comment in comments:
            record = validate_unconfirmed_cancel_result(issue, comment, gateway_repository)
            if record:
                matches.append(record)
        if len(matches) == 1:
            candidates.append(matches[0])
    candidates.sort(key=lambda item: str(item.get("observed_at") or ""))
    return candidates[:MAX_RECORDS]


def write_output(key: str, value: Any) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        raise ValueError("GITHUB_OUTPUT is unavailable")
    with open(path, "a", encoding="utf-8") as handle:
        encoded = value if isinstance(value, str) else json.dumps(value, separators=(",", ":"))
        handle.write(f"{key}={encoded}\n")


def verify_command(record: dict[str, Any], gateway_repository: str) -> None:
    if record.get("reconcile_kind") == "unconfirmed_cancel":
        issue, comment, validated = load_unconfirmed_cancel_record(os.environ["GH_TOKEN"], gateway_repository, record)
        owner, name = validated["repository"].split("/", 1)
        write_output("target_owner", owner)
        write_output("target_repository_name", name)
        write_output("needs_target_observation", "true")
        print(f"Verified unconfirmed workflow-cancel result for Gateway Issue #{issue['number']}.")
        return
    if record.get("untrusted") is True:
        issue, disposition = load_untrusted_target_issue(os.environ["GH_TOKEN"], gateway_repository, record.get("issue_number"))
        write_output("needs_target_observation", "false")
        write_output("untrusted_disposition", disposition)
        print(f"Gateway Issue #{issue['number']} has no unique trusted target marker; disposition={disposition}.")
        return
    issue, comment, validated = load_record(os.environ["GH_TOKEN"], gateway_repository, record)
    owner, name = validated["repository"].split("/", 1)
    write_output("target_owner", owner)
    write_output("target_repository_name", name)
    needs_observation = validated["status"] not in {"target_succeeded", "target_failed", "target_cancelled"}
    write_output("needs_target_observation", "true" if needs_observation else "false")
    print(f"Verified target marker for Gateway Issue #{issue['number']}.")


def target_state(token: str, record: dict[str, Any]) -> tuple[str, str, str | None]:
    owner, name = record["repository"].split("/", 1)
    path = f"/repos/{owner}/{name}/actions/runs/{record['run_id']}"
    try:
        run, _ = request(token, "GET", path)
    except APIError as exc:
        if exc.status in {401, 403, 404}:
            return "target_unavailable", "target run is not currently visible to the scoped observer", None
        return "target_unavailable", "target run could not be read; inspect permissions and availability", None
    except RuntimeError:
        return "target_unavailable", "target run read was interrupted; no redispatch was attempted", None
    if not isinstance(run, dict):
        return "target_unavailable", "target run response was malformed", None
    run_repository = (run.get("repository") or {}).get("full_name")
    # GitHub may omit or return an empty pull_requests association for closed-PR runs.
    # The authenticated dispatch marker plus exact repository, branch, and head SHA are authoritative.
    if (run.get("id") != record["run_id"]
            or not isinstance(run_repository, str) or run_repository.casefold() != record["repository"].casefold()
            or run.get("workflow_id") != record["workflow_id"]
            or str(run.get("path", "")).split("@", 1)[0] != record["workflow_path"]
            or run.get("head_sha") != record["head_sha"]
            or run.get("head_branch") != record["head_branch"]
            or run.get("html_url") != record["run_url"]
            or run.get("event") != "workflow_dispatch"
            or record["request_id"] not in str(run.get("display_title") or run.get("name") or "")
            or (not HEX_SHA.fullmatch(record["target_ref"]) and run.get("head_branch") != record["target_ref"])):
        return "target_unavailable", "target run identity no longer matches the trusted dispatch marker", None
    status = run.get("status")
    conclusion = run.get("conclusion")
    if status in {"queued", "waiting", "requested", "pending"}:
        return "target_queued", "target workflow is queued and awaiting a runner or approval", None
    if status == "in_progress":
        return "target_running", "target workflow is executing", None
    if status == "completed":
        if conclusion == "success":
            return "target_succeeded", "target workflow completed successfully", conclusion
        if conclusion == "cancelled":
            return "target_cancelled", "target workflow was cancelled", conclusion
        return "target_failed", "target workflow completed without success", str(conclusion or "unknown")
    return "target_unavailable", "target workflow returned an unrecognized status", None


def unconfirmed_cancel_state(token: str, record: dict[str, Any]) -> tuple[str, str, str | None]:
    owner, name = record["repository"].split("/", 1)
    path = f"/repos/{owner}/{name}/actions/runs/{record['run_id']}"
    try:
        run, _ = request(token, "GET", path)
    except APIError as exc:
        if exc.status in {401, 403, 404}:
            return "target_unavailable", "target run is not currently visible to the scoped observer", None
        return "target_unavailable", "target run could not be read; manual review remains required", None
    except RuntimeError:
        return "target_unavailable", "target run read was interrupted; no redispatch was attempted", None
    if not isinstance(run, dict):
        return "target_unavailable", "target run response was malformed", None
    run_repository = (run.get("repository") or {}).get("full_name")
    target_ref_matches = (
        record["target_ref"] == run.get("head_branch")
        or record["target_ref"] == f"refs/heads/{run.get('head_branch')}"
        or record["target_ref"] == run.get("head_sha")
    )
    if (run.get("id") != record["run_id"]
            or not isinstance(run_repository, str) or run_repository.casefold() != record["repository"].casefold()
            or run.get("workflow_id") != record["workflow_id"]
            or str(run.get("path", "")).split("@", 1)[0] != record["workflow_path"]
            or run.get("head_sha") != record["head_sha"]
            or run.get("head_branch") != record["head_branch"]
            or run.get("html_url") != record["run_url"]
            or not target_ref_matches):
        return "target_unavailable", "target run identity no longer matches the authenticated cancellation result", None
    status = run.get("status")
    conclusion = run.get("conclusion")
    if status in {"queued", "waiting", "requested", "pending"}:
        return "target_queued", "target workflow is still queued; manual review remains required", None
    if status == "in_progress":
        return "target_running", "target workflow is still running; manual review remains required", None
    if status == "completed":
        if conclusion == "cancelled":
            return "target_cancelled", "target workflow reached completed/cancelled", conclusion
        if conclusion == "success":
            return "target_succeeded", "target workflow completed successfully without cancellation", conclusion
        return "target_failed", "target workflow completed without cancellation", str(conclusion or "unknown")
    return "target_unavailable", "target workflow returned an unrecognized status", None


def post_issue_comment_verified(token: str, owner: str, name: str, issue_number: int, body: str) -> int:
    result, _ = request(token, "POST", f"/repos/{owner}/{name}/issues/{issue_number}/comments", {"body": body})
    comment_id = result.get("id") if isinstance(result, dict) else None
    if type(comment_id) is not int or comment_id <= 0:
        raise ValueError("Gateway reconciliation comment creation did not return a valid ID")
    observed, _ = request(token, "GET", f"/repos/{owner}/{name}/issues/comments/{comment_id}", readback_of=f"/repos/{owner}/{name}/issues/{issue_number}/comments")
    if not isinstance(observed, dict) or observed.get("body") != body:
        raise ValueError("Gateway reconciliation comment failed exact read-after-write verification")
    return comment_id


def reconcile_unconfirmed_cancel(
    token: str, gateway_repository: str, issue: dict[str, Any], record: dict[str, Any]
) -> None:
    owner, name, repository_id = gateway_repository_identity(token, gateway_repository)
    issue_number = record["issue_number"]
    comments_path = f"/repos/{owner}/{name}/issues/{issue_number}/comments?per_page=100"
    comments = paginate(token, comments_path, f"/repos/{owner}/{name}/issues/{issue_number}/comments", repository_id)
    existing = []
    for comment in comments:
        marker = parse_json_marker(comment.get("body"), "gateway-inbox:v1")
        author = comment.get("user") or {}
        if (author.get("login") == BOT_LOGIN and author.get("id") == BOT_ID
                and marker and marker.get("request_id") == record["request_id"]
                and marker.get("status") == "RECONCILED_CANCELLED"):
            existing.append(marker)
    if len(existing) > 1:
        raise ValueError("multiple cancellation reconciliation markers exist for the same request")
    if existing:
        marker = existing[0]
        if (marker.get("request_digest") != record["request_digest"]
                or marker.get("actor_id") != record["actor_id"]
                or marker.get("repository") != record["repository"]
                or marker.get("run_id") != record["run_id"]
                or marker.get("workflow_id") != record["workflow_id"]
                or marker.get("workflow_path") != record["workflow_path"]
                or marker.get("head_sha") != record["head_sha"]
                or marker.get("status") != "RECONCILED_CANCELLED"):
            raise ValueError("existing cancellation reconciliation marker does not match the authenticated request")
    if not existing:
        marker = {
            "schema_version": 1,
            "issue_number": issue_number,
            "request_id": record["request_id"],
            "request_digest": record["request_digest"],
            "actor_id": record["actor_id"],
            "repository": record["repository"],
            "operation": "workflow.run.cancel",
            "run_id": record["run_id"],
            "workflow_id": record["workflow_id"],
            "workflow_path": record["workflow_path"],
            "head_sha": record["head_sha"],
            "head_branch": record["head_branch"],
            "target_ref": record["target_ref"],
            "status": "RECONCILED_CANCELLED",
            "observed_status": "completed",
            "observed_conclusion": "cancelled",
            "retry_authorized": False,
            "evidence_source": "read-only target workflow run observation",
            "reconciled_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        }
        post_issue_comment_verified(
            token, owner, name, issue_number,
            "gateway-inbox:v1\n" + json.dumps(marker, ensure_ascii=False, sort_keys=True, indent=2),
        )
    ensure_issue_label(token, owner, name, "gateway-target-cancelled", "d4c5f9",
                       "Target workflow cancellation verified by read-only terminal reconciliation.")
    add_issue_label(token, owner, name, issue_number, "gateway-target-cancelled")
    close_issue_completed(token, owner, name, issue_number)
    remove_issue_label(token, owner, name, issue_number, "gateway-manual-review")
    remove_issue_label(token, owner, name, issue_number, "gateway-request")
    remove_issue_label(token, owner, name, issue_number, "gateway-target-run")


def ensure_issue_label(token: str, owner: str, name: str, label: str, color: str, description: str) -> None:
    try:
        request(token, "POST", f"/repos/{owner}/{name}/labels", {
            "name": label, "color": color, "description": description,
        })
    except APIError as exc:
        if exc.status != 422:
            raise
        request(
            token,
            "PATCH",
            f"/repos/{owner}/{name}/labels/{urllib.parse.quote(label, safe='')}",
            {"color": color, "description": description},
        )
    observed, _ = request(token, "GET", f"/repos/{owner}/{name}/labels/{urllib.parse.quote(label, safe='')}", readback_of=f"/repos/{owner}/{name}/labels")
    if not isinstance(observed, dict) or observed.get("name") != label or observed.get("color") != color or observed.get("description") != description:
        raise ValueError("repository label failed exact read-after-write verification")


def remove_issue_label(token: str, owner: str, name: str, issue_number: int, label: str) -> None:
    try:
        request(token, "DELETE", f"/repos/{owner}/{name}/issues/{issue_number}/labels/{urllib.parse.quote(label, safe='')}")
    except APIError as exc:
        if exc.status != 404:
            raise
    labels, _ = request(token, "GET", f"/repos/{owner}/{name}/issues/{issue_number}/labels?per_page=100", readback_of=f"/repos/{owner}/{name}/issues/{issue_number}/labels/{urllib.parse.quote(label, safe='')}")
    if not isinstance(labels, list) or any(isinstance(item, dict) and item.get("name") == label for item in labels):
        raise ValueError("issue label removal failed exact read-after-write verification")


def add_issue_label(token: str, owner: str, name: str, issue_number: int, label: str) -> None:
    request(token, "POST", f"/repos/{owner}/{name}/issues/{issue_number}/labels", {"labels": [label]})
    labels, _ = request(token, "GET", f"/repos/{owner}/{name}/issues/{issue_number}/labels?per_page=100", readback_of=f"/repos/{owner}/{name}/issues/{issue_number}/labels")
    if not isinstance(labels, list) or not any(isinstance(item, dict) and item.get("name") == label for item in labels):
        raise ValueError("issue label addition failed exact read-after-write verification")


def close_issue_completed(token: str, owner: str, name: str, issue_number: int) -> None:
    request(token, "PATCH", f"/repos/{owner}/{name}/issues/{issue_number}", {
        "state": "closed", "state_reason": "completed", "assignees": [],
    })
    observed, _ = request(token, "GET", f"/repos/{owner}/{name}/issues/{issue_number}")
    if not isinstance(observed, dict) or observed.get("state") != "closed" or observed.get("state_reason") != "completed":
        raise ValueError("terminal issue closure failed exact read-after-write verification")

def close_gateway_receipt_keep_target_observer_index(token: str, gateway_repository: str, issue: dict[str, Any]) -> str:
    """Close the Gateway delivery receipt while a read-only target observer remains indexed."""
    number=issue.get("number")
    if type(number) is not int or number<=0:
        raise ValueError("target lifecycle Issue number is invalid")
    owner,name=gateway_repository.split("/",1)
    close_issue_completed(token,owner,name,number)
    remove_issue_label(token,owner,name,number,"gateway-request")
    return "closed_observation_active"


def close_issue_not_planned(token: str, owner: str, name: str, issue_number: int) -> None:
    request(token, "PATCH", f"/repos/{owner}/{name}/issues/{issue_number}", {
        "state": "closed", "state_reason": "not_planned", "assignees": [],
    })
    observed, _ = request(token, "GET", f"/repos/{owner}/{name}/issues/{issue_number}")
    if not isinstance(observed, dict) or observed.get("state") != "closed" or observed.get("state_reason") != "not_planned":
        raise ValueError("unconfirmed Gateway receipt closure failed exact read-after-write verification")


def apply_terminal_issue_policy(token: str, gateway_repository: str, issue: dict[str, Any], status: str) -> str:
    """Close the tracker after exact terminal evidence while preserving its outcome label.

    The Issue tracks the request/observation lifecycle, not remediation work. A failed
    or cancelled target run is therefore a completed tracking task, not a successful
    target operation. Persist its outcome label first, close as completed, then remove
    the active observer index. A separate engineering Issue owns any required fix.
    """
    if status not in {"target_succeeded", "target_failed", "target_cancelled"}:
        return "active"
    number = issue.get("number")
    if type(number) is not int or number <= 0:
        raise ValueError("target lifecycle Issue number is invalid")
    owner, name = gateway_repository.split("/", 1)
    if status == "target_succeeded":
        close_issue_completed(token, owner, name, number)
        remove_issue_label(token, owner, name, number, "gateway-target-run")
        remove_issue_label(token, owner, name, number, "gateway-request")
        return "closed_completed"
    if status == "target_failed":
        ensure_issue_label(token, owner, name, "gateway-target-failed", "b60205",
                           "Terminal target workflow failed; remediation is separate. No automatic replay.")
        add_issue_label(token, owner, name, number, "gateway-target-failed")
        close_issue_completed(token, owner, name, number)
        remove_issue_label(token, owner, name, number, "gateway-target-run")
        remove_issue_label(token, owner, name, number, "gateway-request")
        return "closed_failed"
    ensure_issue_label(token, owner, name, "gateway-target-cancelled", "d4c5f9",
                       "Target workflow cancelled; follow-up is separate. No automatic replay.")
    add_issue_label(token, owner, name, number, "gateway-target-cancelled")
    close_issue_completed(token, owner, name, number)
    remove_issue_label(token, owner, name, number, "gateway-target-run")
    remove_issue_label(token, owner, name, number, "gateway-request")
    return "closed_cancelled"


def target_unavailable_requires_finalization(comment: dict[str, Any], now: datetime | None = None) -> bool:
    """Finalize an unobservable target receipt after 60 minutes of bounded observation."""
    created_at = comment.get("created_at")
    if not isinstance(created_at, str):
        return False
    try:
        created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    return (current - created).total_seconds() >= 3600


def finalize_unavailable_target_receipt(token: str, gateway_repository: str, issue: dict[str, Any]) -> str:
    """Finalize the Gateway dispatch receipt when the target run cannot be observed.

    The target run's availability is not a reason to leave a Gateway Issue open.
    Preserve an audit label, remove the observer index, and never replay the dispatch.
    """
    number = issue.get("number")
    if type(number) is not int or number <= 0:
        raise ValueError("target lifecycle Issue number is invalid")
    owner, name = gateway_repository.split("/", 1)
    ensure_issue_label(
        token, owner, name, "gateway-target-unavailable", "b60205",
        "Target workflow run could not be observed; Gateway dispatch receipt is finalized. Target follow-up is target-owned; no automatic replay.",
    )
    add_issue_label(token, owner, name, number, "gateway-target-unavailable")
    close_issue_completed(token, owner, name, number)
    remove_issue_label(token, owner, name, number, "gateway-target-run")
    remove_issue_label(token, owner, name, number, "gateway-manual-review")
    remove_issue_label(token, owner, name, number, "gateway-request")
    return "closed_unavailable"



def finalize_unconfirmed_cancel(token: str, gateway_repository: str, issue: dict[str, Any]) -> str:
    """Close an unconfirmed cancellation receipt; target-run progress is not a Gateway backlog."""
    number=issue.get("number")
    if type(number) is not int or number<=0:
        raise ValueError("unconfirmed cancellation Issue number is invalid")
    owner,name=gateway_repository.split("/",1)
    ensure_issue_label(
        token,owner,name,"gateway-result-unconfirmed","b60205",
        "Closed Gateway request receipt with an unconfirmed cancellation outcome; no automatic replay or open manual-review task.",
    )
    add_issue_label(token,owner,name,number,"gateway-result-unconfirmed")
    close_issue_not_planned(token,owner,name,number)
    for label in ("gateway-request","gateway-target-run","gateway-manual-review"):
        remove_issue_label(token,owner,name,number,label)
    return "closed_unconfirmed"


def update_gateway_result_target_outcome(token: str, gateway_repository: str, issue_number: int, record: dict[str, Any], status: str, conclusion: str | None) -> None:
    """Persist the independently observed target conclusion in the original result comment."""
    owner, name, repository_id = gateway_repository_identity(token, gateway_repository)
    comments = paginate(token, f"/repos/{owner}/{name}/issues/{issue_number}/comments?per_page=100",
                        f"/repos/{owner}/{name}/issues/{issue_number}/comments", repository_id)
    matches = []
    for comment in comments:
        author, body = comment.get("user") or {}, comment.get("body")
        if (author.get("login"), author.get("id")) not in RESULT_BOT_IDENTITIES or not isinstance(body, str) or not body.startswith("gateway-result:v1"):
            continue
        if not re.search(r"(?m)^Request: " + re.escape(str(record["request_id"])) + r"\s*$", body):
            continue
        prefix, separator, _raw = body.partition("JSON result:\n")
        if not separator:
            continue
        result = extract_result_json(body)
        if result is None:
            continue
        if not isinstance(result, dict):
            continue
        data = result.get("data")
        if result.get("request_id") == record["request_id"] and isinstance(data, dict) and data.get("run_id") == record["run_id"] and data.get("run_url") == record["run_url"]:
            matches.append((comment, result, prefix))
    if len(matches) != 1:
        raise ValueError("the exact Gateway result comment is missing or ambiguous; terminal tracker remains open")
    comment, result, prefix = matches[0]
    data = result.setdefault("data", {})
    data["status"] = status
    data["conclusion"] = conclusion
    data["target_workflow"] = {
        "status": status, "conclusion": conclusion, "run_id": record["run_id"], "run_url": record["run_url"],
        "observed_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
    }
    prefix = re.sub(r"(?m)^Target workflow:.*\n?", "", prefix).rstrip()
    prefix += f"\nTarget workflow: {status} ({conclusion or 'unknown'})\n"
    updated_body = prefix + "JSON result:\n" + render_result_json(result)
    request(token, "PATCH", f"/repos/{owner}/{name}/issues/comments/{comment['id']}", {"body": updated_body})
    observed, _ = request(token, "GET", f"/repos/{owner}/{name}/issues/comments/{comment['id']}")
    if not isinstance(observed, dict) or observed.get("body") != updated_body:
        raise ValueError("Gateway result comment update failed exact read-after-write verification")


def observe_command(record: dict[str, Any], gateway_repository: str) -> None:
    gateway_token = os.environ["GH_TOKEN"]
    if record.get("reconcile_kind") == "unconfirmed_cancel":
        issue, comment, validated = load_unconfirmed_cancel_record(gateway_token, gateway_repository, record)
        status, summary, conclusion = unconfirmed_cancel_state(os.environ["GH_APP_TOKEN"], validated)
        if status == "target_cancelled":
            reconcile_unconfirmed_cancel(gateway_token, gateway_repository, issue, validated)
            disposition = "reconciled_cancelled"
            write_output("queue_wakeup", "true")
        else:
            disposition = finalize_unconfirmed_cancel(gateway_token, gateway_repository, issue)
        summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as handle:
                handle.write(f"- Issue #{validated['issue_number']}: unconfirmed cancel reconciliation={disposition}; {summary}.\\n")
        print(f"Issue #{validated['issue_number']}: {status}; {disposition}.")
        return
    if record.get("untrusted") is True:
        issue, evidence = load_untrusted_target_issue(gateway_token, gateway_repository, record.get("issue_number"))
        if evidence == "stale_index":
            owner, name = gateway_repository.split("/", 1)
            remove_issue_label(gateway_token, owner, name, issue["number"], "gateway-target-run")
            disposition = "stale_index_removed"
        else:
            disposition = finalize_unavailable_target_receipt(gateway_token, gateway_repository, issue)
        summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as handle:
                handle.write(f"- Issue #{issue['number']}: uncorrelated target marker; tracker={disposition}.\\n")
        print(f"Issue #{issue['number']}: uncorrelated target marker disposition={disposition}.")
        return
    issue, comment, validated = load_record(gateway_token, gateway_repository, record)
    write_output("queue_wakeup", "false")
    if validated["status"] in {"target_succeeded", "target_failed", "target_cancelled"}:
        marker = parse_json_marker(comment.get("body"), MARKER) or {}
        update_gateway_result_target_outcome(gateway_token, gateway_repository, validated["issue_number"], validated, validated["status"], marker.get("observed_conclusion"))
        disposition = apply_terminal_issue_policy(gateway_token, gateway_repository, issue, validated["status"])
        summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as handle:
                handle.write(f"- Issue #{validated['issue_number']}: terminal tracker cleanup={disposition}.\\n")
        print(f"Issue #{validated['issue_number']}: terminal tracker cleanup={disposition}.")
        return
    status, summary, conclusion = target_state(os.environ["GH_APP_TOKEN"], validated)
    marker = parse_json_marker(comment.get("body"), MARKER)
    if marker is None:
        raise ValueError("target marker became invalid before update")
    marker.update({
        "status": status,
        "observed_status": status,
        "observed_conclusion": conclusion,
        "observed_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "observation_summary": summary,
    })
    body = MARKER + "\n" + json.dumps(marker, ensure_ascii=False, sort_keys=True, indent=2)
    owner, name = gateway_repository.split("/", 1)
    request(gateway_token, "PATCH", f"/repos/{owner}/{name}/issues/comments/{validated['comment_id']}", {"body": body})
    observed_comment, _ = request(gateway_token, "GET", f"/repos/{owner}/{name}/issues/comments/{validated['comment_id']}")
    if not isinstance(observed_comment, dict) or observed_comment.get("body") != body:
        raise ValueError("target lifecycle marker update failed exact read-after-write verification")
    if status in {"target_succeeded", "target_failed", "target_cancelled"}:
        update_gateway_result_target_outcome(gateway_token, gateway_repository, validated["issue_number"], validated, status, conclusion)
        disposition = apply_terminal_issue_policy(gateway_token, gateway_repository, issue, status)
    elif status == "target_unavailable" and target_unavailable_requires_finalization(comment):
        disposition = finalize_unavailable_target_receipt(gateway_token, gateway_repository, issue)
    else:
        disposition = close_gateway_receipt_keep_target_observer_index(gateway_token, gateway_repository, issue)
    if status in {"target_succeeded", "target_failed", "target_cancelled"}:
        write_output("queue_wakeup", "true")
    summary_line = f"- Issue #{validated['issue_number']}: **{status}** — {summary}; tracker={disposition} ([target run]({validated['run_url']}))"
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as handle:
            handle.write(summary_line + "\n")
    print(f"Issue #{validated['issue_number']}: {status}.")


def _main() -> int:
    MUTATION_EVIDENCE.clear()
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("discover", "verify", "observe"))
    parser.add_argument("--record-json", default=os.environ.get("RECORD_JSON", ""))
    parser.add_argument("--gateway-repository", default=os.environ.get("GATEWAY_REPOSITORY", os.environ.get("GITHUB_REPOSITORY", "")))
    args = parser.parse_args()
    if not REPOSITORY.fullmatch(args.gateway_repository):
        raise SystemExit("Gateway repository identity is invalid")
    token = os.environ.get("GH_TOKEN", "")
    if args.command == "discover":
        records = discover(token, args.gateway_repository)
        write_output("matrix", records)
        print(f"Discovered {len(records)} eligible target workflow lifecycle records.")
        return 0
    try:
        record = json.loads(args.record_json)
    except json.JSONDecodeError as exc:
        raise SystemExit("target observation record JSON is invalid") from exc
    try:
        if args.command == "verify":
            verify_command(record, args.gateway_repository)
        else:
            observe_command(record, args.gateway_repository)
        return 0
    finally:
        summary = mutation_evidence_summary(MUTATION_EVIDENCE)
        if os.environ.get("GITHUB_OUTPUT"):
            write_output("mutation_count", str(summary["mutation_count"]))
            write_output("mutation_evidence_sha256", summary["mutation_evidence_sha256"])
        summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_path and summary["mutation_count"]:
            with open(summary_path, "a", encoding="utf-8") as handle:
                handle.write(f"- Mutation evidence: {summary['mutation_count']} writes; sha256={summary['mutation_evidence_sha256']}\n")


def main() -> int:
    usage = ApiUsageCollector("gateway.target_workflow_observer", "GH-005")
    try:
        with capture_api_usage(usage):
            return _main()
    finally:
        write_usage_artifact(usage)


if __name__ == "__main__":
    raise SystemExit(main())
