"""Strict validation for repository-local, issue-triggered agent tasks."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any

REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
TASK_TYPES = frozenset({"test", "build", "inspect", "cleanup-branches"})
MARKER = "agent-task:v1"

class TaskError(ValueError):
    """Raised when a task request or repository policy is invalid."""

def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise TaskError(f"duplicate JSON field: {key}")
        result[key] = value
    return result

def strict_json_loads(value: str) -> Any:
    return json.loads(value, object_pairs_hook=_unique_object)

@dataclass(frozen=True)
class Task:
    request_id: str
    task_type: str
    ref: str

    @classmethod
    def parse(cls, body: str) -> "Task":
        if not isinstance(body, str) or len(body.encode("utf-8")) > 8192:
            raise TaskError("task body must be text no larger than 8 KiB")
        lines = body.splitlines()
        if not lines or lines[0].strip() != MARKER:
            raise TaskError("missing exact agent-task:v1 marker")
        payload_text = "\n".join(lines[1:]).strip()
        try:
            payload: Any = strict_json_loads(payload_text)
        except (json.JSONDecodeError, TypeError) as exc:
            raise TaskError("task payload must be valid JSON") from exc
        required = {"schema_version", "request_id", "task_type", "ref"}
        if not isinstance(payload, dict) or set(payload) != required:
            raise TaskError("task payload must contain exactly schema_version, request_id, task_type, and ref")
        if type(payload["schema_version"]) is not int or payload["schema_version"] != 1:
            raise TaskError("unsupported task schema_version")
        request_id = payload["request_id"]
        if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
            raise TaskError("invalid request_id")
        task_type = payload["task_type"]
        if not isinstance(task_type, str) or task_type not in TASK_TYPES:
            raise TaskError("task_type must be test, build, inspect, or cleanup-branches")
        ref = payload["ref"]
        if not isinstance(ref, str) or not SHA_RE.fullmatch(ref):
            raise TaskError("ref must be a full lowercase 40-character commit SHA")
        return cls(request_id=request_id, task_type=task_type, ref=ref)

def validate_policy(policy: dict[str, Any], *, actor_id: int, task: Task) -> str:
    if not isinstance(policy, dict) or set(policy) != {
        "schema_version", "gateway_ref", "trusted_actor_ids", "enabled_task_types"
    }:
        raise TaskError("repository policy has an invalid shape")
    if type(policy["schema_version"]) is not int or policy["schema_version"] != 1:
        raise TaskError("unsupported repository policy version")
    gateway_ref = policy["gateway_ref"]
    if not isinstance(gateway_ref, str) or not SHA_RE.fullmatch(gateway_ref):
        raise TaskError("gateway_ref must be a full lowercase 40-character commit SHA")
    actors = policy["trusted_actor_ids"]
    if not isinstance(actors, list) or not actors or any(type(value) is not int or value <= 0 for value in actors):
        raise TaskError("trusted_actor_ids must be a non-empty array of positive numeric GitHub user IDs")
    if len(set(actors)) != len(actors):
        raise TaskError("trusted_actor_ids must not contain duplicates")
    if type(actor_id) is not int or actor_id <= 0 or actor_id not in actors:
        raise TaskError("authenticated GitHub actor is not authorized")
    enabled = policy["enabled_task_types"]
    if not isinstance(enabled, list) or not enabled or any(not isinstance(value, str) or value not in TASK_TYPES for value in enabled):
        raise TaskError("enabled_task_types must be a non-empty subset of the fixed task allowlist")
    if len(set(enabled)) != len(enabled):
        raise TaskError("enabled_task_types must not contain duplicates")
    if task.task_type not in enabled:
        raise TaskError("task_type is not enabled by this repository's policy")
    return gateway_ref
