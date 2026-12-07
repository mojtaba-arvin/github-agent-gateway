"""Strict contracts for opt-in target-repository GitHub operations.

These validators are used only by the protected repository-operations workflow.
They never authenticate to GitHub or perform writes.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any

from .task import REQUEST_ID_RE, SHA_RE, TaskError, strict_json_loads

DISPATCH_MARKER = "agent-workflow-dispatch:v1"
DELETE_MARKER = "agent-branch-delete:v1"
LABEL_CREATE_MARKER = "agent-label-create:v1"
WORKFLOW_PATH_RE = re.compile(r"^\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")


@dataclass(frozen=True)
class WorkflowDispatchRequest:
    request_id: str
    workflow: str
    inputs: dict[str, str]
    request_id_input: str


@dataclass(frozen=True)
class LabelCreateRequest:
    request_id: str
    name: str
    color: str
    description: str


@dataclass(frozen=True)
class BranchDeleteRequest:
    request_id: str
    branch: str
    expected_sha: str


def _marked_object(body: str, marker: str) -> dict[str, Any]:
    if not isinstance(body, str) or len(body.encode("utf-8")) > 8192:
        raise TaskError("operation request must be text no larger than 8192 bytes")
    lines = body.splitlines()
    if not lines or lines[0].strip() != marker:
        raise TaskError(f"missing exact {marker} marker")
    try:
        value = strict_json_loads("\n".join(lines[1:]).strip())
    except (json.JSONDecodeError, TypeError) as exc:
        raise TaskError("operation payload must be valid JSON without duplicate keys") from exc
    if not isinstance(value, dict):
        raise TaskError("operation payload must be a JSON object")
    return value


def parse_workflow_dispatch_request(body: str, policy: dict[str, Any]) -> WorkflowDispatchRequest:
    payload = _marked_object(body, DISPATCH_MARKER)
    if set(payload) != {"schema_version", "request_id", "workflow", "inputs"}:
        raise TaskError("dispatch request contains unknown or missing fields")
    if type(payload["schema_version"]) is not int or payload["schema_version"] != 1:
        raise TaskError("unsupported dispatch schema_version")
    request_id = payload["request_id"]
    workflow = payload["workflow"]
    inputs = payload["inputs"]
    if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
        raise TaskError("invalid dispatch request_id")
    if not isinstance(workflow, str) or not WORKFLOW_PATH_RE.fullmatch(workflow):
        raise TaskError("workflow must be a repository workflow file path")
    workflows = policy.get("workflows") if isinstance(policy, dict) else None
    if not isinstance(workflows, dict) or workflow not in workflows:
        raise TaskError("workflow is not allowlisted by protected repository policy")
    spec = workflows[workflow]
    if not isinstance(spec, dict) or spec.get("ref") != "default_branch":
        raise TaskError("allowlisted workflow must use the protected default branch")
    definitions = spec.get("inputs")
    request_id_input = spec.get("request_id_input")
    if not isinstance(request_id_input, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", request_id_input):
        raise TaskError("allowlisted workflow must define a request_id_input for run correlation")
    if not isinstance(definitions, dict) or request_id_input not in definitions or not isinstance(inputs, dict):
        raise TaskError("workflow inputs and policy definitions must be objects")
    if set(inputs) - (set(definitions) - {request_id_input}):
        raise TaskError("dispatch contains inputs not declared by the allowlist")
    if request_id_input in inputs:
        raise TaskError("request_id_input is reserved and supplied by the executor")
    normalized: dict[str, str] = {}
    for name, rule in definitions.items():
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", name):
            raise TaskError("invalid allowlisted workflow input name")
        if not isinstance(rule, dict):
            raise TaskError("invalid workflow input policy")
        required = rule.get("required", False)
        if type(required) is not bool:
            raise TaskError("workflow input required flag must be boolean")
        if required and name not in inputs and name != request_id_input:
            raise TaskError(f"required workflow input is missing: {name}")
        if name not in inputs:
            continue
        value = inputs[name]
        maximum = rule.get("max_length", 256)
        pattern = rule.get("pattern", "^[A-Za-z0-9._/-]*$")
        if type(maximum) is not int or not 1 <= maximum <= 1024:
            raise TaskError("invalid maximum workflow input length in policy")
        if not isinstance(value, str) or len(value) > maximum or any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise TaskError(f"invalid workflow input value: {name}")
        if not isinstance(pattern, str) or len(pattern) > 256:
            raise TaskError("invalid workflow input pattern in policy")
        try:
            if re.fullmatch(pattern, value) is None:
                raise TaskError(f"workflow input value violates policy: {name}")
        except re.error as exc:
            raise TaskError("invalid regular expression in workflow input policy") from exc
        normalized[name] = value
    normalized[request_id_input] = request_id
    return WorkflowDispatchRequest(request_id, workflow, normalized, request_id_input)



def parse_label_create_request(body: str) -> LabelCreateRequest:
    payload = _marked_object(body, LABEL_CREATE_MARKER)
    if set(payload) != {"schema_version", "request_id", "name", "color", "description"}:
        raise TaskError("label-create request contains unknown or missing fields")
    if type(payload["schema_version"]) is not int or payload["schema_version"] != 1:
        raise TaskError("unsupported label-create schema_version")
    request_id, name, color, description = (
        payload["request_id"], payload["name"], payload["color"], payload["description"]
    )
    if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
        raise TaskError("invalid label-create request_id")
    if (not isinstance(name, str) or not name or len(name) > 50 or name != name.strip()
            or any(ord(char) < 32 or ord(char) == 127 for char in name)):
        raise TaskError("label name must be 1-50 characters without surrounding whitespace or control characters")
    if not isinstance(color, str) or re.fullmatch(r"[0-9A-Fa-f]{6}", color) is None:
        raise TaskError("label color must contain exactly six hexadecimal characters without #")
    if (not isinstance(description, str) or len(description) > 100
            or any(ord(char) < 32 or ord(char) == 127 for char in description)):
        raise TaskError("label description must be at most 100 characters without control characters")
    return LabelCreateRequest(request_id, name, color.upper(), description)


def parse_branch_delete_request(body: str) -> BranchDeleteRequest:
    payload = _marked_object(body, DELETE_MARKER)
    if set(payload) != {"schema_version", "request_id", "branch", "expected_sha"}:
        raise TaskError("branch-delete request contains unknown or missing fields")
    if type(payload["schema_version"]) is not int or payload["schema_version"] != 1:
        raise TaskError("unsupported branch-delete schema_version")
    request_id, branch, expected_sha = payload["request_id"], payload["branch"], payload["expected_sha"]
    if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
        raise TaskError("invalid branch-delete request_id")
    if not isinstance(branch, str) or not BRANCH_RE.fullmatch(branch):
        raise TaskError("invalid branch name")
    if branch.startswith("/") or branch.startswith("refs/") or branch.endswith("/") or ".." in branch or "//" in branch or "@{" in branch or branch.endswith(".lock"):
        raise TaskError("invalid branch ref")
    if not isinstance(expected_sha, str) or not SHA_RE.fullmatch(expected_sha):
        raise TaskError("expected_sha must be a full lowercase commit SHA")
    return BranchDeleteRequest(request_id, branch, expected_sha)


def operation_preview_digest(*, repository: str, default_branch: str, default_branch_head: str,
                             operation: str, request_id: str, event_id: str, actor_id: int,
                             policy_sha: str, operation_data: dict[str, Any],
                             before_state: dict[str, Any]) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise TaskError("repository identity must be resolved from workflow context")
    if not isinstance(default_branch, str) or not default_branch or not SHA_RE.fullmatch(default_branch_head):
        raise TaskError("protected default-branch identity is invalid")
    if operation not in {"workflow.dispatch", "branch.delete", "label.create"}:
        raise TaskError("unsupported repository operation")
    if not isinstance(event_id, str) or not event_id.isdigit() or type(actor_id) is not int or actor_id <= 0:
        raise TaskError("event and actor identity are required")
    if not SHA_RE.fullmatch(policy_sha):
        raise TaskError("policy commit SHA is required")
    preview = {
        "schema_version": 1, "repository": repository.lower(),
        "default_branch": default_branch, "default_branch_head": default_branch_head,
        "operation": operation, "request_id": request_id, "event_id": event_id,
        "actor_id": actor_id, "policy_sha": policy_sha,
        "operation_data": operation_data, "before_state": before_state,
    }
    canonical = json.dumps(preview, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return {"preview": preview, "digest": hashlib.sha256(canonical.encode("utf-8")).hexdigest()}
