"""Typed, fail-closed request contract for the privileged GitHub control plane."""
from __future__ import annotations
from dataclasses import dataclass
import hashlib, json, re
from typing import Any
from .task import REQUEST_ID_RE, TaskError, strict_json_loads

MARKER = "agent-admin:v1"
POLICY_VERSION = "control-plane-v1"
OWNER = "mojtaba-arvin"
TEMPLATE_REPOSITORY = f"{OWNER}/github-project-template"
SEED_REPOSITORY = f"{OWNER}/github-agent-gateway"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
TOPIC_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,48}[a-z0-9])?$")

@dataclass(frozen=True)
class Request:
    request_id: str
    operation: str
    repository: str | None = None
    name: str | None = None
    description_present: bool = False
    description: str | None = None
    topics_present: bool = False
    topics: tuple[str, ...] | None = None
    visibility: str | None = None
    license: str | None = None

def parse_request(body: str) -> Request:
    if not isinstance(body, str) or len(body.encode("utf-8")) > 8192:
        raise TaskError("request must be text no larger than 8192 bytes")
    lines = body.splitlines()
    if not lines or lines[0].strip() != MARKER:
        raise TaskError(f"missing exact {MARKER} marker")
    try:
        data = strict_json_loads("\n".join(lines[1:]).strip())
    except (json.JSONDecodeError, TypeError) as exc:
        raise TaskError("payload must be valid JSON without duplicate keys") from exc
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise TaskError("unsupported schema or non-object payload")
    rid, op = data.get("request_id"), data.get("operation")
    if not isinstance(rid, str) or not REQUEST_ID_RE.fullmatch(rid):
        raise TaskError("invalid request_id")
    if op == "repository.publish_template_seed":
        if set(data) != {"schema_version", "request_id", "operation"}:
            raise TaskError("seed request contains unknown or missing fields")
        return Request(rid, op)
    if op == "repository.create_from_template":
        required = {"schema_version", "request_id", "operation", "name", "description", "visibility", "license"}
        if set(data) != required:
            raise TaskError("create request must contain exactly the documented fields")
        name, desc = data["name"], data["description"]
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            raise TaskError("invalid repository name")
        if not isinstance(desc, str) or len(desc) > 350 or any(ord(c) < 32 or ord(c) == 127 for c in desc):
            raise TaskError("invalid description")
        if data["visibility"] not in {"public", "private"} or data["license"] != "MIT":
            raise TaskError("visibility must be explicit and license must be MIT")
        return Request(rid, op, name=name, description=desc, visibility=data["visibility"], license=data["license"])
    if op == "repository.update_metadata":
        allowed = {"schema_version", "request_id", "operation", "repository", "description", "topics"}
        if set(data) - allowed or not {"schema_version", "request_id", "operation", "repository"}.issubset(data):
            raise TaskError("metadata request contains unknown or missing fields")
        repo = data["repository"]
        if not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            raise TaskError("repository must be owner/name")
        if repo.split("/", 1)[0].lower() != OWNER:
            raise TaskError("repository is outside configured owner scope")
        dp, tp = "description" in data, "topics" in data
        desc, raw_topics = data.get("description"), data.get("topics")
        if dp and desc is not None and (not isinstance(desc, str) or len(desc) > 350 or any(ord(c) < 32 or ord(c) == 127 for c in desc)):
            raise TaskError("description must be null or a safe string up to 350 characters")
        topics = None
        if tp:
            if not isinstance(raw_topics, list) or len(raw_topics) > 20 or any(not isinstance(x, str) or not TOPIC_RE.fullmatch(x) for x in raw_topics) or len(set(raw_topics)) != len(raw_topics):
                raise TaskError("topics must be up to 20 unique lowercase kebab-case values")
            topics = tuple(raw_topics)
        if not dp and not tp:
            raise TaskError("metadata request must explicitly set description and/or topics")
        return Request(rid, op, repository=repo.lower(), description_present=dp, description=desc, topics_present=tp, topics=topics)
    raise TaskError("unsupported control-plane operation")

def build_preview(request: Request, *, event_id: str, actor_id: int, before_state: dict[str, Any], policy_version: str = POLICY_VERSION) -> dict[str, Any]:
    if not isinstance(event_id, str) or not re.fullmatch(r"[0-9]{1,30}", event_id):
        raise TaskError("event_id must be a numeric GitHub issue/comment ID")
    if type(actor_id) is not int or actor_id <= 0 or not isinstance(before_state, dict):
        raise TaskError("invalid actor identity or server-resolved before state")
    if request.operation == "repository.update_metadata":
        if set(before_state) != {"description", "topics"} or not isinstance(before_state["topics"], list):
            raise TaskError("metadata before state is invalid")
        if before_state["description"] is not None and (not isinstance(before_state["description"], str) or len(before_state["description"]) > 350):
            raise TaskError("metadata before description is invalid")
        if len(before_state["topics"]) > 20 or any(not isinstance(x, str) or not TOPIC_RE.fullmatch(x) for x in before_state["topics"]):
            raise TaskError("metadata before topics are invalid")
        after = {
            "description": request.description if request.description_present else before_state["description"],
            "topics": sorted(request.topics or ()) if request.topics_present else sorted(before_state["topics"]),
        }
        resource = request.repository
    else:
        if before_state != {"target_exists": False}:
            raise TaskError("creation requires server-verified target absence")
        after = {"name": request.name or "github-project-template", "visibility": request.visibility or "public",
                 "license": request.license or "MIT", "description": request.description or "Reusable, public-safe GitHub project template and bootstrap manifest."}
        resource = f"{OWNER}/{after['name']}"
    preview = {"policy_version": policy_version, "request_id": request.request_id, "operation": request.operation,
               "event_id": event_id, "actor_id": actor_id, "resource": resource, "before": before_state, "after": after}
    raw = json.dumps(preview, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return {"preview": preview, "digest": hashlib.sha256(raw.encode()).hexdigest()}
