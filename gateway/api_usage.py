"""Sanitized per-operation telemetry for GitHub API requests.

The collector records only normalized route families and allowlisted rate-limit
headers. It never stores credentials, raw URLs, request/response bodies, or
repository/ref identifiers.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, Token
from threading import Lock
from typing import Any, Iterator
from urllib.parse import urlsplit

from .rate_limit import safe_rate_limit_headers

_ACTIVE_COLLECTOR: ContextVar["ApiUsageCollector | None"] = ContextVar(
    "gateway_api_usage_collector", default=None
)

_ROUTE_SEGMENTS = {
    "actions", "branches", "check-runs", "check-suites", "commits", "compare", "contents",
    "deployments", "environments", "issues", "labels", "milestones",
    "pulls", "releases", "rulesets", "tags", "topics",
}
_GIT_SEGMENTS = {"blobs", "commits", "ref", "refs", "trees"}


def normalize_route_family(endpoint: str, api_family: str) -> str:
    """Return a low-cardinality route family without owner, repo, ID, ref, or query."""
    if api_family == "graphql":
        return "graphql"
    if api_family == "upload":
        return "upload"
    path = urlsplit(str(endpoint)).path.strip("/")
    parts = path.split("/") if path else []
    if len(parts) >= 3 and parts[0] == "repos":
        tail = parts[3:]
        if not tail:
            return "repository"
        first = tail[0]
        if first == "git":
            second = tail[1] if len(tail) > 1 and tail[1] in _GIT_SEGMENTS else "other"
            return "repository.git." + second
        if first in _ROUTE_SEGMENTS:
            return "repository." + first
        return "repository.other"
    if parts[:2] == ["installation", "repositories"]:
        return "installation.repositories"
    if parts[:2] == ["app", "installations"]:
        return "app.installations"
    if parts and parts[0] == "graphql":
        return "graphql"
    return "other"


def _status_class(status_code: int | None) -> str:
    if status_code is None:
        return "transport_error"
    return f"{status_code // 100}xx"


class ApiUsageCollector:
    """Thread-safe aggregate of actual HTTP attempts for one logical operation."""

    def __init__(self, operation: str, capability_id: str) -> None:
        self.operation = operation
        self.capability_id = capability_id
        self._lock = Lock()
        self._request_count = 0
        self._elapsed_ms = 0
        self._groups: dict[tuple[str, str, str, str, str, str], dict[str, Any]] = {}
        self._rate_limits: dict[tuple[str, str], dict[str, str]] = {}

    def record(
        self,
        *,
        credential_kind: str,
        api_family: str,
        method: str,
        endpoint: str,
        status_code: int | None,
        elapsed_ms: int,
        headers: Any = None,
        rate_limit_cost: int | None = None,
    ) -> None:
        if credential_kind not in {"installation", "app_jwt", "user", "job_token", "anonymous", "unknown"}:
            credential_kind = "unknown"
        if api_family not in {"rest", "graphql", "upload"}:
            api_family = "other"
        if not isinstance(method, str) or not method.isalpha() or len(method) > 12:
            method = "OTHER"
        method = method.upper()
        route = normalize_route_family(endpoint, api_family)
        status = _status_class(status_code)
        safe_headers = safe_rate_limit_headers(headers)
        resource = safe_headers.get("x-ratelimit-resource", "unknown")
        duration = max(0, int(elapsed_ms))
        key = (credential_kind, api_family, method, route, status, resource)
        with self._lock:
            self._request_count += 1
            self._elapsed_ms += duration
            group = self._groups.setdefault(key, {
                "credential_kind": credential_kind,
                "api_family": api_family,
                "method": method,
                "route_family": route,
                "status_class": status,
                "rate_limit_resource": resource,
                "count": 0,
                "elapsed_ms": 0,
            })
            group["count"] += 1
            group["elapsed_ms"] += duration
            if type(rate_limit_cost) is int and rate_limit_cost > 0:
                group["rate_limit_cost"] = group.get("rate_limit_cost", 0) + rate_limit_cost
            if safe_headers:
                limit_key = (credential_kind, resource)
                self._rate_limits[limit_key] = {
                    key.removeprefix("x-ratelimit-"): value
                    for key, value in safe_headers.items()
                }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            groups = [dict(value) for value in self._groups.values()]
            rate_limits = [
                {"credential_kind": scope, "resource": resource, **dict(values)}
                for (scope, resource), values in self._rate_limits.items()
            ]
            return {
                "schema_version": 1,
                "operation": self.operation,
                "capability_id": self.capability_id,
                "request_count": self._request_count,
                "elapsed_ms": self._elapsed_ms,
                "groups": sorted(
                    groups,
                    key=lambda item: (
                        item["credential_kind"], item["api_family"], item["route_family"],
                        item["method"], item["status_class"], item["rate_limit_resource"],
                    ),
                ),
                "rate_limits": sorted(
                    rate_limits, key=lambda item: (item["credential_kind"], item["resource"])
                ),
            }

    def render_markdown(self) -> str:
        data = self.snapshot()
        lines = [
            "### GitHub API usage",
            f"- Operation: `{data['operation']}` ({data['capability_id']})",
            f"- HTTP attempts: {data['request_count']}",
            f"- Aggregate elapsed time: {data['elapsed_ms']} ms",
            "",
            "| Credential | API | Method | Route family | Status | Resource | Calls | Elapsed ms |",
            "|---|---|---|---|---|---|---:|---:|",
        ]
        for item in data["groups"]:
            lines.append(
                "| {credential_kind} | {api_family} | {method} | {route_family} | "
                "{status_class} | {rate_limit_resource} | {count} | {elapsed_ms} |".format(**item)
            )
        if not data["groups"]:
            lines.append("| — | — | — | — | — | — | 0 | 0 |")
        if data["rate_limits"]:
            lines.extend(["", "| Credential | Resource | Limit | Remaining | Reset (UTC epoch) | Retry-After |",
                          "|---|---|---:|---:|---:|---:|"])
            for item in data["rate_limits"]:
                lines.append(
                    f"| {item['credential_kind']} | {item['resource']} | "
                    f"{item.get('limit', '—')} | {item.get('remaining', '—')} | "
                    f"{item.get('reset', '—')} | {item.get('retry-after', '—')} |"
                )
        return "\n".join(lines) + "\n"


@contextmanager
def capture_api_usage(collector: ApiUsageCollector) -> Iterator[ApiUsageCollector]:
    token: Token[ApiUsageCollector | None] = _ACTIVE_COLLECTOR.set(collector)
    try:
        yield collector
    finally:
        _ACTIVE_COLLECTOR.reset(token)


def record_api_request(**values: Any) -> None:
    """Record one HTTP attempt when a logical-operation collector is active.

    Telemetry is deliberately best-effort and must never alter API execution.
    """
    collector = _ACTIVE_COLLECTOR.get()
    if collector is not None:
        try:
            collector.record(**values)
        except Exception:
            pass
