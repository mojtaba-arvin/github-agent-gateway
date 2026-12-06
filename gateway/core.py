"""Pure, deterministic command validation, authorization, scheduling, and state logic."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any, Iterable

ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:-]{7,127}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
PRIORITIES = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
OPERATIONS = {
    "issues.create", "issues.update", "issues.comment", "issues.add_labels",
    "pull_requests.create", "repository.dispatch",
}
STATES = {"queued", "claimed", "running", "succeeded", "failed", "blocked"}
TERMINAL = {"succeeded", "failed", "blocked"}

class CommandError(ValueError):
    """A command is malformed, unauthorized, or in an invalid state."""

@dataclass(frozen=True)
class Command:
    request_id: str
    idempotency_key: str
    actor_id: int
    repository: str
    operation: str
    priority: str
    payload: dict[str, Any]
    created_at: datetime
    schema_version: int = 1

    @classmethod
    def parse(cls, raw: str | dict[str, Any]) -> "Command":
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
        except (json.JSONDecodeError, TypeError) as exc:
            raise CommandError("command must be valid JSON") from exc
        if not isinstance(data, dict):
            raise CommandError("command must be a JSON object")
        required = {"schema_version", "request_id", "idempotency_key", "actor_id", "repository", "operation", "priority", "payload", "created_at"}
        if set(data) != required:
            raise CommandError(f"command fields must be exactly: {', '.join(sorted(required))}")
        if isinstance(data["schema_version"], bool) or data["schema_version"] != 1:
            raise CommandError("unsupported schema_version")
        if not isinstance(data["request_id"], str) or not ID_RE.fullmatch(data["request_id"]):
            raise CommandError("invalid request_id")
        if not isinstance(data["idempotency_key"], str) or not ID_RE.fullmatch(data["idempotency_key"]):
            raise CommandError("invalid idempotency_key")
        if isinstance(data["actor_id"], bool) or not isinstance(data["actor_id"], int) or data["actor_id"] <= 0:
            raise CommandError("actor_id must be a positive immutable numeric GitHub user ID")
        if not isinstance(data["repository"], str) or not REPO_RE.fullmatch(data["repository"]):
            raise CommandError("repository must be owner/name")
        if not isinstance(data["operation"], str) or data["operation"] not in OPERATIONS:
            raise CommandError("operation is not in the supported allowlist")
        if not isinstance(data["priority"], str) or data["priority"] not in PRIORITIES:
            raise CommandError("priority must be P0, P1, P2, or P3")
        if not isinstance(data["payload"], dict):
            raise CommandError("payload must be an object")
        if len(json.dumps(data["payload"], separators=(",", ":"))) > 16384:
            raise CommandError("payload exceeds the 16 KiB limit")
        if not isinstance(data["created_at"], str):
            raise CommandError("created_at must be an ISO-8601 timestamp")
        try:
            created = datetime.fromisoformat(data["created_at"].replace("Z", "+00:00"))
        except ValueError as exc:
            raise CommandError("created_at must be an ISO-8601 timestamp") from exc
        if created.tzinfo is None:
            raise CommandError("created_at must include a timezone")
        return cls(data["request_id"], data["idempotency_key"], data["actor_id"], data["repository"], data["operation"], data["priority"], data["payload"], created, 1)

    def fingerprint(self) -> str:
        stable = {"actor_id": self.actor_id, "repository": self.repository, "operation": self.operation, "payload": self.payload}
        return hashlib.sha256(json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

def authorize(command: Command, *, actor_ids: Iterable[int], repositories: Iterable[str], operations: Iterable[str] = OPERATIONS) -> None:
    if command.actor_id not in set(actor_ids):
        raise CommandError("actor is not authorized (numeric user ID mismatch)")
    if command.repository not in set(repositories):
        raise CommandError("target repository is not allowlisted")
    if command.operation not in set(operations):
        raise CommandError("operation is not authorized")

def validate_payload(command: Command) -> None:
    p = command.payload
    shapes = {
        "issues.create": ({"title", "body", "labels"}, {"title"}),
        "issues.update": ({"issue_number", "title", "body", "state", "labels"}, {"issue_number"}),
        "issues.comment": ({"issue_number", "body"}, {"issue_number", "body"}),
        "issues.add_labels": ({"issue_number", "labels"}, {"issue_number", "labels"}),
        "pull_requests.create": ({"title", "body", "head", "base", "draft"}, {"title", "head", "base"}),
        "repository.dispatch": ({"event_type", "client_payload"}, {"event_type"}),
    }
    allowed, required = shapes[command.operation]
    if set(p) - allowed or not required.issubset(p):
        raise CommandError("payload contains unknown fields or omits required fields")
    for key in ("title", "body", "head", "base", "event_type"):
        if key in p and (not isinstance(p[key], str) or not p[key].strip() or len(p[key]) > (256 if key == "title" else 65536)):
            raise CommandError(f"invalid {key}")
    if "issue_number" in p and (isinstance(p["issue_number"], bool) or not isinstance(p["issue_number"], int) or p["issue_number"] <= 0):
        raise CommandError("issue_number must be a positive integer")
    if "labels" in p and (not isinstance(p["labels"], list) or len(p["labels"]) > 20 or not all(isinstance(x, str) and x.strip() and len(x) <= 50 for x in p["labels"])):
        raise CommandError("labels must be an array of at most 20 non-empty strings")
    if "draft" in p and not isinstance(p["draft"], bool):
        raise CommandError("draft must be boolean")
    if "client_payload" in p and not isinstance(p["client_payload"], dict):
        raise CommandError("client_payload must be an object")
    if "state" in p and p["state"] not in {"open", "closed"}:
        raise CommandError("state must be open or closed")

def effective_priority(command: Command, now: datetime, *, aging_minutes: int = 60) -> tuple[int, datetime, str]:
    """Lower tuple wins. Aging promotes one tier per interval, never above P0."""
    elapsed = max(0, int((now - command.created_at).total_seconds() // 60))
    promotion = elapsed // max(1, aging_minutes)
    rank = max(0, PRIORITIES[command.priority] - promotion)
    return rank, command.created_at, command.request_id

def select_next(commands: Iterable[Command], now: datetime) -> Command | None:
    pending = list(commands)
    return min(pending, key=lambda c: effective_priority(c, now)) if pending else None

def transition(current: str, target: str) -> str:
    allowed = {"queued": {"claimed", "blocked"}, "claimed": {"running", "queued", "blocked"}, "running": {"succeeded", "failed", "blocked", "queued"}, "succeeded": set(), "failed": {"queued"}, "blocked": {"queued"}}
    if current not in STATES or target not in allowed[current]:
        raise CommandError(f"invalid state transition: {current} -> {target}")
    return target

def idempotency_marker(key: str) -> str:
    return "agent-gateway:idempotency:" + hashlib.sha256(key.encode()).hexdigest()

def stale_claimed(state: str, claimed_at: datetime, now: datetime, lease_minutes: int) -> bool:
    return state in {"claimed", "running"} and (now - claimed_at).total_seconds() > max(1, lease_minutes) * 60
