"""Versioned, fail-closed contract for the Gateway GitHub App API inbox.

The transport is GitHub Issues; this module contains no credentials or network code.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any

from .task import REQUEST_ID_RE, SHA_RE, TaskError, strict_json_loads

MARKER = "gateway-request:v1"
MAX_BODY_BYTES = 60_000
MAX_PARAM_DEPTH = 8
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
COLOR_RE = re.compile(r"^[0-9a-fA-F]{6}$")
HEX40_RE = SHA_RE

# App permission names map to the inputs accepted by actions/create-github-app-token.
PERMISSION_INPUTS = {
    "actions": "actions",
    "administration": "administration",
    "checks": "checks",
    "contents": "contents",
    "deployments": "deployments",
    "issues": "issues",
    "metadata": "metadata",
    "organization_projects": "organization-projects",
    "pull_requests": "pull-requests",
    "secrets": "secrets",
    "environments": "environments",
}

@dataclass(frozen=True)
class Operation:
    capability_id: str
    permissions: dict[str, str]
    required: frozenset[str]
    optional: frozenset[str] = frozenset()
    high_risk: bool = False
    graphql: bool = False

# The registry is the only public API surface. Callers never submit an HTTP method,
# URL, host, arbitrary GraphQL document, Authorization header, or token.
OPERATIONS: dict[str, Operation] = {
    "workflow.dispatch": Operation("GH-001", {"actions":"write","contents":"read"}, frozenset({"workflow","ref","inputs","request_id_input"})),
    "workflow.run.get": Operation("GH-002", {"actions":"read"}, frozenset({"run_id"})),
    "workflow.run.cancel": Operation("GH-002", {"actions":"write"}, frozenset({"run_id"}), high_risk=True),
    "rest.labels.list": Operation("GH-003", {"issues":"read"}, frozenset()),
    "rest.labels.create": Operation("GH-006", {"issues":"write"}, frozenset({"name","color"}), frozenset({"description"})),
    "rest.labels.update": Operation("GH-006", {"issues":"write"}, frozenset({"name"}), frozenset({"new_name","color","description"})),
    "rest.labels.delete": Operation("GH-006", {"issues":"write"}, frozenset({"name"}), high_risk=True),
    "rest.refs.delete": Operation("GH-005", {"contents":"write","administration":"read"}, frozenset({"ref","expected_sha"}), high_risk=True),
    "rest.tags.list": Operation("GH-007", {"contents":"read"}, frozenset()),
    "rest.tags.create": Operation("GH-007", {"contents":"write"}, frozenset({"tag","target_sha","message"}), frozenset({"tagger_name","tagger_email"}), high_risk=True),
    "rest.tags.delete": Operation("GH-007", {"contents":"write"}, frozenset({"tag","expected_sha"}), high_risk=True),
    "rest.releases.list": Operation("GH-008", {"contents":"read"}, frozenset()),
    "rest.releases.create": Operation("GH-008", {"contents":"write"}, frozenset({"tag_name","name"}), frozenset({"body","draft","prerelease","target_commitish"}), high_risk=True),
    "rest.releases.update": Operation("GH-008", {"contents":"write"}, frozenset({"release_id"}), frozenset({"name","body","draft","prerelease"}), high_risk=True),
    "rest.releases.publish": Operation("GH-008", {"contents":"write"}, frozenset({"release_id"}), high_risk=True),
    "rest.releases.delete": Operation("GH-008", {"contents":"write"}, frozenset({"release_id"}), high_risk=True),
    "rest.releases.asset_upload": Operation("GH-008", {"contents":"write"}, frozenset({"release_id","name","content_type","content_base64"}), high_risk=True),
    "rest.check_runs.list": Operation("GH-009", {"checks":"read"}, frozenset({"sha"})),
    "rest.deployments.list": Operation("GH-010", {"deployments":"read"}, frozenset(), frozenset({"ref","environment","task"})),
    "rest.deployment_statuses.list": Operation("GH-010", {"deployments":"read"}, frozenset({"deployment_id"})),
    "rest.environments.list": Operation("GH-011", {"environments":"read"}, frozenset()),
    "rest.repository.metadata.get": Operation("GH-012", {"metadata":"read"}, frozenset()),
    "rest.repository.metadata.update": Operation("GH-012", {"administration":"write"}, frozenset(), frozenset({"description","topics"}), high_risk=True),
    "rest.rulesets.list": Operation("GH-013", {"administration":"read"}, frozenset()),
    "rest.rulesets.get": Operation("GH-013", {"administration":"read"}, frozenset({"ruleset_id"})),
    "rest.branch_protection.get": Operation("GH-013", {"administration":"read"}, frozenset({"branch"})),
    "rest.rulesets.create": Operation("GH-014", {"administration":"write"}, frozenset({"ruleset"}), high_risk=True),
    "rest.rulesets.update": Operation("GH-014", {"administration":"write"}, frozenset({"ruleset_id","ruleset"}), high_risk=True),
    "rest.actions.secrets.list": Operation("GH-015", {"secrets":"read"}, frozenset()),
    "rest.actions.secrets.get": Operation("GH-015", {"secrets":"read"}, frozenset({"name"})),
    "rest.actions.secrets.delete": Operation("GH-015", {"secrets":"write"}, frozenset({"name"}), high_risk=True),
    "rest.actions.variables.list": Operation("GH-015", {"actions":"read"}, frozenset()),
    "rest.actions.variables.get": Operation("GH-015", {"actions":"read"}, frozenset({"name"})),
    "rest.actions.variables.create": Operation("GH-015", {"actions":"write"}, frozenset({"name","value"}), high_risk=True),
    "rest.actions.variables.update": Operation("GH-015", {"actions":"write"}, frozenset({"name","value"}), high_risk=True),
    "rest.actions.variables.delete": Operation("GH-015", {"actions":"write"}, frozenset({"name"}), high_risk=True),
    "rest.pull_request.review_comment.create": Operation("GH-016", {"pull_requests":"write"}, frozenset({"pull_number","commit_id","path","line","side","body"}), frozenset({"start_line","start_side"})),
    "rest.milestones.list": Operation("GH-017", {"issues":"read"}, frozenset()),
    "rest.milestones.create": Operation("GH-017", {"issues":"write"}, frozenset({"title"}), frozenset({"description","due_on","state"})),
    "rest.milestones.update": Operation("GH-017", {"issues":"write"}, frozenset({"milestone_number"}), frozenset({"title","description","due_on","state"}), high_risk=True),
    "rest.milestones.delete": Operation("GH-017", {"issues":"write"}, frozenset({"milestone_number"}), high_risk=True),
    "graphql.projects.list": Operation("GH-018", {"organization_projects":"read"}, frozenset({"organization"}), frozenset({"first","after"}), graphql=True),
    "graphql.projects.fields": Operation("GH-018", {"organization_projects":"read"}, frozenset({"organization","project_number"}), graphql=True),
    "graphql.projects.add_item": Operation("GH-018", {"organization_projects":"write","issues":"read"}, frozenset({"organization","project_number","content_node_id"}), graphql=True, high_risk=True),
    "graphql.projects.update_field": Operation("GH-018", {"organization_projects":"write"}, frozenset({"organization","project_id","item_id","field_id","value"}), graphql=True, high_risk=True),
    "graphql.projects.remove_item": Operation("GH-018", {"organization_projects":"write"}, frozenset({"organization","project_id","item_id"}), graphql=True, high_risk=True),
}

# Capability-to-operation coverage is explicit so a new API family cannot silently
# disappear from the implementation registry.
CAPABILITY_TRANSPORTS = {
    "GH-001": ("workflow.dispatch",),
    "GH-002": ("workflow.run.get", "workflow.run.cancel"),
    "GH-003": tuple(name for name in OPERATIONS if name.startswith("rest.")),
    "GH-004": tuple(name for name in OPERATIONS if name.startswith("graphql.")),
    "GH-005": ("rest.refs.delete",),
    "GH-006": ("rest.labels.list", "rest.labels.create", "rest.labels.update", "rest.labels.delete"),
    "GH-007": ("rest.tags.list", "rest.tags.create", "rest.tags.delete"),
    "GH-008": tuple(name for name in OPERATIONS if name.startswith("rest.releases.")),
    "GH-009": ("rest.check_runs.list",),
    "GH-010": ("rest.deployments.list", "rest.deployment_statuses.list"),
    "GH-011": ("rest.environments.list",),
    "GH-012": ("rest.repository.metadata.get", "rest.repository.metadata.update"),
    "GH-013": ("rest.rulesets.list", "rest.rulesets.get", "rest.branch_protection.get"),
    "GH-014": ("rest.rulesets.create", "rest.rulesets.update"),
    "GH-015": tuple(name for name in OPERATIONS if name.startswith("rest.actions.secrets.") or name.startswith("rest.actions.variables.")),
    "GH-016": ("rest.pull_request.review_comment.create",),
    "GH-017": tuple(name for name in OPERATIONS if name.startswith("rest.milestones.")),
    "GH-018": tuple(name for name in OPERATIONS if name.startswith("graphql.projects.")),
}

@dataclass(frozen=True)
class GatewayRequest:
    request_id: str
    operation: str
    repository: str
    params: dict[str, Any]
    spec: Operation

    @property
    def permissions(self) -> dict[str, str]:
        return dict(self.spec.permissions)

def _check_json_depth(value: Any, depth: int = 0) -> None:
    if depth > MAX_PARAM_DEPTH:
        raise TaskError("request parameters exceed maximum nesting depth")
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > 128:
                raise TaskError("parameter keys must be short strings")
            _check_json_depth(item, depth + 1)
    elif isinstance(value, list):
        if len(value) > 1000:
            raise TaskError("parameter arrays exceed the maximum size")
        for item in value:
            _check_json_depth(item, depth + 1)
    elif isinstance(value, str) and len(value.encode("utf-8")) > 48_000:
        raise TaskError("a string parameter exceeds the maximum size")
    elif not (value is None or isinstance(value, (str, int, float, bool))):
        raise TaskError("unsupported JSON value")

def parse_request(body: str) -> GatewayRequest:
    if not isinstance(body, str) or len(body.encode("utf-8")) > MAX_BODY_BYTES:
        raise TaskError("Gateway request must be text no larger than 60 KB")
    lines = body.splitlines()
    if not lines or lines[0].strip() != MARKER:
        raise TaskError(f"missing exact {MARKER} marker")
    try:
        data = strict_json_loads("\n".join(lines[1:]).strip())
    except (json.JSONDecodeError, TypeError) as exc:
        raise TaskError("request must be valid JSON without duplicate keys") from exc
    if not isinstance(data, dict) or set(data) != {"schema_version","request_id","operation","target","params"}:
        raise TaskError("request must contain exactly schema_version, request_id, operation, target, and params")
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise TaskError("unsupported schema_version")
    rid, operation = data["request_id"], data["operation"]
    if not isinstance(rid, str) or not REQUEST_ID_RE.fullmatch(rid):
        raise TaskError("invalid request_id")
    if not isinstance(operation, str) or operation not in OPERATIONS:
        raise TaskError("unsupported operation")
    target = data["target"]
    if not isinstance(target, dict) or set(target) != {"repository"}:
        raise TaskError("target must contain exactly one repository field")
    repository = target["repository"]
    if not isinstance(repository, str) or not REPOSITORY_RE.fullmatch(repository):
        raise TaskError("target.repository must be owner/name")
    params = data["params"]
    if not isinstance(params, dict):
        raise TaskError("params must be a JSON object")
    _check_json_depth(params)
    spec = OPERATIONS[operation]
    keys = set(params)
    allowed = spec.required | spec.optional
    if keys - allowed or spec.required - keys:
        missing = sorted(spec.required - keys)
        extra = sorted(keys - allowed)
        raise TaskError(f"invalid parameters; missing={missing}, unknown={extra}")
    for key, value in params.items():
        if isinstance(value, str) and any(ord(c) < 32 and c not in "\n\t" for c in value):
            raise TaskError(f"parameter {key} contains control characters")
    if operation.startswith("workflow."):
        if "workflow" in params and (not isinstance(params["workflow"], str) or not re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", params["workflow"])):
            raise TaskError("workflow must be a filename or numeric workflow ID, not a URL")
        if "ref" in params and (not isinstance(params["ref"], str) or len(params["ref"]) > 255 or params["ref"].startswith("-")):
            raise TaskError("invalid workflow ref")
        if "request_id_input" in params and (not isinstance(params["request_id_input"],str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}",params["request_id_input"])):
            raise TaskError("request_id_input must be a valid workflow_dispatch input name")
        if "inputs" in params and not isinstance(params["inputs"], dict):
            raise TaskError("workflow inputs must be a JSON object")
        if "inputs" in params and any(re.search(r"(secret|token|password|private.?key|credential)",key,re.I) for key in params["inputs"]):
            raise TaskError("workflow inputs must not carry credentials or secrets")
        if "inputs" in params and (len(params["inputs"]) > 50 or any(not isinstance(k,str) or not isinstance(v,str) or len(v)>1024 for k,v in params["inputs"].items())):
            raise TaskError("workflow inputs must be a bounded string map")
        if "run_id" in params and (type(params["run_id"]) is not int or params["run_id"] <= 0):
            raise TaskError("run_id must be a positive integer")
    if "sha" in params and (not isinstance(params["sha"],str) or not HEX40_RE.fullmatch(params["sha"])):
        raise TaskError("sha must be a full lowercase commit SHA")
    if "expected_sha" in params and (not isinstance(params["expected_sha"],str) or not HEX40_RE.fullmatch(params["expected_sha"])):
        raise TaskError("expected_sha must be a full lowercase commit SHA")
    if "target_sha" in params and (not isinstance(params["target_sha"],str) or not HEX40_RE.fullmatch(params["target_sha"])):
        raise TaskError("target_sha must be a full lowercase commit SHA")
    if "color" in params and (not isinstance(params["color"],str) or not COLOR_RE.fullmatch(params["color"])):
        raise TaskError("color must be six hexadecimal characters")
    if "name" in params and (not isinstance(params["name"],str) or not NAME_RE.fullmatch(params["name"])):
        raise TaskError("invalid resource name")
    if "new_name" in params and (not isinstance(params["new_name"],str) or not NAME_RE.fullmatch(params["new_name"])):
        raise TaskError("invalid new resource name")
    if "value" in params and isinstance(params["value"],str) and len(params["value"])>48000:
        raise TaskError("value exceeds the maximum size")
    if "content_type" in params and (not isinstance(params["content_type"],str) or not re.fullmatch(r"[A-Za-z0-9.+-]+/[A-Za-z0-9.+-]+",params["content_type"])):
        raise TaskError("invalid content_type")
    if "tag" in params and (not isinstance(params["tag"],str) or not NAME_RE.fullmatch(params["tag"])):
        raise TaskError("invalid tag")
    if "branch" in params and (not isinstance(params["branch"],str) or not BRANCH_RE.fullmatch(params["branch"]) or ".." in params["branch"] or "//" in params["branch"]):
        raise TaskError("invalid branch")
    if "organization" in params:
        if not isinstance(params["organization"],str) or not NAME_RE.fullmatch(params["organization"]) or params["organization"].lower() != repository.split("/",1)[0].lower():
            raise TaskError("organization must match the target repository owner")
    if "content_base64" in params and (not isinstance(params["content_base64"],str) or len(params["content_base64"]) > 32_000):
        raise TaskError("asset content must be base64 and no larger than 24 KB")
    for key in ("run_id","release_id","deployment_id","milestone_number","pull_number","line","start_line","ruleset_id","project_number","first"):
        if key in params and (type(params[key]) is not int or params[key] <= 0):
            raise TaskError(f"{key} must be a positive integer")
    if "ref" in params and operation == "rest.refs.delete" and (not isinstance(params["ref"],str) or not params["ref"].startswith("heads/") or any(x in params["ref"] for x in ("..","//","~","^",":"))):
        raise TaskError("ref must be one safe branch ref under heads/")
    if "value" in params and not isinstance(params["value"], (str,dict,list,bool,int,float)):
        raise TaskError("invalid value")
    if operation.startswith("rest.actions.variables.") and "value" in params and not isinstance(params["value"],str):
        raise TaskError("Actions variable value must be a string")
    if operation.startswith("graphql.projects.") and repository.split("/",1)[0].lower() != str(params.get("organization","")).lower():
        raise TaskError("organization Projects operations must target the same organization as the repository")
    return GatewayRequest(rid, operation, repository.lower(), params, spec)

def permission_outputs(request: GatewayRequest) -> dict[str, str]:
    values = {name: "" for name in PERMISSION_INPUTS}
    values["metadata"] = "read"
    for permission, access in request.permissions.items():
        values[permission] = access
    return values

def request_digest(body: str) -> str:
    import hashlib
    return hashlib.sha256(body.encode("utf-8")).hexdigest()
