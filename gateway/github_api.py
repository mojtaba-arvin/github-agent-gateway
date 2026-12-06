"""Allowlisted GitHub REST executor. No arbitrary URL, GraphQL, or shell operation."""
from __future__ import annotations
import json
import os
import urllib.error
import urllib.request
from typing import Any
from .core import Command, CommandError, authorize, validate_payload

API = "https://api.github.com"

def _request(token: str, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    if not path.startswith("/repos/") or ".." in path or "?" in path or "#" in path:
        raise CommandError("invalid internal GitHub API path")
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(API + path, data=data, method=method, headers={
        "Accept": "application/vnd.github+json", "Authorization": "Bearer " + token,
        "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json",
        "User-Agent": "github-agent-gateway/0.1",
    })
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            body = response.read(1_000_001)
            if len(body) > 1_000_000:
                raise CommandError("GitHub API response exceeded the size limit")
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read(2048).decode("utf-8", "replace")
        raise CommandError(f"GitHub API returned HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise CommandError(f"GitHub API request failed: {type(exc).__name__}") from exc

def execute(command: Command, token: str | None = None, *, authenticated_actor_id: int,
            actor_ids: list[int], repositories: list[str], operations: list[str]) -> dict[str, Any]:
    validate_payload(command)
    if command.actor_id != authenticated_actor_id:
        raise CommandError("command actor_id does not match authenticated workflow actor")
    authorize(command, actor_ids=actor_ids, repositories=repositories, operations=operations)
    credential = token or os.environ.get("GATEWAY_TOKEN", "")
    if not credential:
        raise CommandError("GATEWAY_TOKEN is required")
    repo = command.repository
    p = command.payload
    if command.operation == "issues.create":
        body = {k: p[k] for k in ("title", "body", "labels") if k in p}
        result = _request(credential, "POST", f"/repos/{repo}/issues", body)
    elif command.operation == "issues.update":
        number = p["issue_number"]
        body = {k: p[k] for k in ("title", "body", "state", "labels") if k in p}
        result = _request(credential, "PATCH", f"/repos/{repo}/issues/{number}", body)
    elif command.operation == "issues.comment":
        result = _request(credential, "POST", f"/repos/{repo}/issues/{p['issue_number']}/comments", {"body": p["body"]})
    elif command.operation == "issues.add_labels":
        result = _request(credential, "POST", f"/repos/{repo}/issues/{p['issue_number']}/labels", {"labels": p["labels"]})
    elif command.operation == "pull_requests.create":
        body = {k: p[k] for k in ("title", "body", "head", "base", "draft") if k in p}
        result = _request(credential, "POST", f"/repos/{repo}/pulls", body)
    elif command.operation == "repository.dispatch":
        if not p["event_type"].startswith("agent-") or len(p["event_type"]) > 100:
            raise CommandError("event_type must be a bounded agent-* event")
        result = _request(credential, "POST", f"/repos/{repo}/dispatches", {"event_type": p["event_type"], "client_payload": p.get("client_payload", {})})
        return {"accepted": True, "repository": repo, "event_type": p["event_type"], "http_status": 204}
    else:
        raise CommandError("operation is not implemented")
    return {key: result.get(key) for key in ("id", "number", "node_id", "html_url", "state", "title", "url") if result.get(key) is not None}
