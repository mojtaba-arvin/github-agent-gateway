"""Strict request contract for the protected GitHub Projects v2 executor.

This module validates data only. It never authenticates or performs API calls.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any

from .task import REQUEST_ID_RE, TaskError, strict_json_loads

PROJECT_V2_MARKER = "agent-project-v2:v1"
MAX_ISSUES = 50
OWNER_RE = re.compile(r"^[A-Za-z0-9-]{1,39}$")


@dataclass(frozen=True)
class ProjectV2Request:
    request_id: str
    title: str
    description: str
    issue_numbers: tuple[int, ...]


def parse_project_v2_request(body: str) -> ProjectV2Request:
    if not isinstance(body, str) or len(body.encode("utf-8")) > 8192:
        raise TaskError("project request must be text no larger than 8192 bytes")
    lines = body.splitlines()
    if not lines or lines[0].strip() != PROJECT_V2_MARKER:
        raise TaskError(f"missing exact {PROJECT_V2_MARKER} marker")
    try:
        payload = strict_json_loads("\n".join(lines[1:]).strip())
    except (json.JSONDecodeError, TypeError) as exc:
        raise TaskError("project payload must be valid JSON without duplicate keys") from exc
    if not isinstance(payload, dict) or set(payload) != {
        "schema_version", "request_id", "operation", "title", "description", "issue_numbers"
    }:
        raise TaskError("project request contains unknown or missing fields")
    if type(payload["schema_version"]) is not int or payload["schema_version"] != 1:
        raise TaskError("unsupported project schema_version")
    if payload["operation"] != "project.create_and_populate":
        raise TaskError("unsupported Projects v2 operation")
    request_id = payload["request_id"]
    title = payload["title"]
    description = payload["description"]
    numbers = payload["issue_numbers"]
    if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
        raise TaskError("invalid project request_id")
    if not isinstance(title, str) or not title.strip() or title != title.strip() or len(title) > 100:
        raise TaskError("project title must be 1-100 characters without surrounding whitespace")
    if any(ord(c) < 32 or ord(c) == 127 for c in title):
        raise TaskError("project title contains control characters")
    if not isinstance(description, str) or len(description) > 5000:
        raise TaskError("project description must be at most 5000 characters")
    if any(ord(c) < 32 and c not in "\n\t" or ord(c) == 127 for c in description):
        raise TaskError("project description contains unsupported control characters")
    if not isinstance(numbers, list) or not 1 <= len(numbers) <= MAX_ISSUES:
        raise TaskError(f"issue_numbers must contain 1-{MAX_ISSUES} issue numbers")
    if any(type(number) is not int or number <= 0 for number in numbers):
        raise TaskError("issue_numbers must contain positive integers")
    if len(set(numbers)) != len(numbers):
        raise TaskError("issue_numbers must not contain duplicates")
    return ProjectV2Request(request_id, title, description, tuple(numbers))


def project_preview_digest(*, repository: str, default_branch: str, default_branch_head: str,
                           request: ProjectV2Request, event_id: str, actor_id: int,
                           policy_sha: str, issue_nodes: list[dict[str, Any]]) -> dict[str, Any]:
    import hashlib

    from .task import SHA_RE

    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise TaskError("repository identity must come from workflow context")
    if not isinstance(default_branch, str) or not default_branch or not SHA_RE.fullmatch(default_branch_head):
        raise TaskError("protected default-branch identity is invalid")
    if not isinstance(event_id, str) or not event_id.isdigit() or type(actor_id) is not int or actor_id <= 0:
        raise TaskError("event and actor identity are required")
    if not SHA_RE.fullmatch(policy_sha):
        raise TaskError("policy commit SHA is required")
    expected = set(request.issue_numbers)
    observed = {item.get("number") for item in issue_nodes}
    if expected != observed or any(not isinstance(item.get("node_id"), str) or not item["node_id"] for item in issue_nodes):
        raise TaskError("resolved issue node IDs do not match the requested issue numbers")
    preview = {
        "schema_version": 1,
        "repository": repository.lower(),
        "default_branch": default_branch,
        "default_branch_head": default_branch_head,
        "request_id": request.request_id,
        "event_id": event_id,
        "actor_id": actor_id,
        "policy_sha": policy_sha,
        "title": request.title,
        "description": request.description,
        "issues": sorted(issue_nodes, key=lambda item: item["number"]),
    }
    canonical = json.dumps(preview, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return {"preview": preview, "digest": hashlib.sha256(canonical.encode("utf-8")).hexdigest()}
