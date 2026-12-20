"""Sanitized per-operation telemetry for GitHub API requests.

The collector records only normalized route families and allowlisted rate-limit
headers. It never stores credentials, raw URLs, request/response bodies, or
repository/ref identifiers.
"""
from __future__ import annotations

from contextlib import contextmanager
import re
from contextvars import ContextVar, Token
from threading import Lock
import time
from typing import Any, Iterator, Mapping
from urllib.parse import urlsplit

from .admission import ResourceClass, resource_class_for_request
from .rate_limit import retry_at_epoch, safe_rate_limit_headers

_ACTIVE_COLLECTOR: ContextVar["ApiUsageCollector | None"] = ContextVar(
    "gateway_api_usage_collector", default=None
)

_ROUTE_SEGMENTS = {
    "actions", "branches", "check-runs", "check-suites", "commits", "compare", "contents",
    "deployments", "environments", "issues", "labels", "milestones",
    "pulls", "releases", "rulesets", "tags", "topics",
}
_GIT_SEGMENTS = {"blobs", "commits", "ref", "refs", "trees"}
_OPERATION_VARIANT_PATTERN = re.compile(r"^[a-z0-9._-]{1,64}$")
_BOOTSTRAP_ADOPTION_VARIANTS = frozenset({
    "template_update_preview", "template_update_apply", "repository_admin_audit",
    "repository_admin_record", "apply",
})
_BOOTSTRAP_SELF_ADOPTION_VARIANTS = frozenset({
    "self_adoption_preview", "self_adoption_apply",
})


def operation_variant_for_request(
    operation: str,
    params: Mapping[str, Any] | None = None,
    *,
    graphql_mutation: bool = False,
) -> str:
    """Return a low-cardinality, allowlisted variant for materially different request costs."""
    if operation == "graphql.request":
        return "mutation" if graphql_mutation else "query"
    if operation in {"bootstrap.adoption", "bootstrap.self_adoption"}:
        mode = params.get("operation") if isinstance(params, Mapping) else None
        allowed = (
            _BOOTSTRAP_ADOPTION_VARIANTS
            if operation == "bootstrap.adoption"
            else _BOOTSTRAP_SELF_ADOPTION_VARIANTS
        )
        return mode if isinstance(mode, str) and mode in allowed else "unknown"
    return "default"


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

    def __init__(self, operation: str, capability_id: str, operation_variant: str = "default") -> None:
        if not isinstance(operation_variant, str) or not _OPERATION_VARIANT_PATTERN.fullmatch(operation_variant):
            raise ValueError("operation variant must be a bounded lowercase identifier")
        self.operation = operation
        self.capability_id = capability_id
        self.operation_variant = operation_variant
        self._lock = Lock()
        self._request_count = 0
        self._elapsed_ms = 0
        self._groups: dict[tuple[str, str, str, str, str, str, str], dict[str, Any]] = {}
        self._rate_limits: dict[tuple[str, str], dict[str, Any]] = {}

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
        secondary_rate_limit: bool = False,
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
        resource_class = resource_class_for_request(
            api_family, resource, secondary_rate_limit=secondary_rate_limit,
        )
        resource_class_name = resource_class.value
        observed_at_epoch = int(time.time())
        duration = max(0, int(elapsed_ms))
        key = (credential_kind, api_family, method, route, status, resource, resource_class_name)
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
                "resource_class": resource_class_name,
                "secondary_rate_limit": bool(secondary_rate_limit),
                "count": 0,
                "elapsed_ms": 0,
                "observed_cost_units": 0,
                "cost_units_known_count": 0,
            })
            group["count"] += 1
            group["elapsed_ms"] += duration
            group["secondary_rate_limit"] = bool(
                group.get("secondary_rate_limit", False) or secondary_rate_limit
            )
            if type(rate_limit_cost) is int and rate_limit_cost > 0:
                group["rate_limit_cost"] = group.get("rate_limit_cost", 0) + rate_limit_cost
            if resource_class == ResourceClass.GRAPHQL_POINTS:
                if type(rate_limit_cost) is int and rate_limit_cost > 0:
                    group["observed_cost_units"] += rate_limit_cost
                    group["cost_units_known_count"] += 1
            elif resource_class in {ResourceClass.REST_CORE, ResourceClass.SEARCH, ResourceClass.UPLOAD}:
                group["observed_cost_units"] += 1
                group["cost_units_known_count"] += 1
            if safe_headers or secondary_rate_limit:
                limit_key = (credential_kind, resource_class_name)
                snapshot: dict[str, Any] = {
                    key.removeprefix("x-ratelimit-"): value
                    for key, value in safe_headers.items()
                }
                snapshot.update({
                    "resource": resource if resource != "unknown" else (
                        "secondary" if secondary_rate_limit else "unknown"
                    ),
                    "resource_class": resource_class_name,
                    "observed_at_epoch": observed_at_epoch,
                })
                if resource_class == ResourceClass.SECONDARY:
                    for field in ("limit", "remaining", "reset", "used"):
                        snapshot.pop(field, None)
                remaining = safe_headers.get("x-ratelimit-remaining")
                reset = safe_headers.get("x-ratelimit-reset")
                if resource_class != ResourceClass.SECONDARY:
                    if isinstance(remaining, str) and remaining.isdigit():
                        snapshot["remaining_units"] = int(remaining)
                    if isinstance(reset, str) and reset.isdigit():
                        snapshot["reset_at_epoch"] = int(reset)
                snapshot["secondary_rate_limit"] = bool(secondary_rate_limit)
                retry_after = safe_headers.get("retry-after")
                if retry_after:
                    snapshot["retry_after_epoch"] = retry_at_epoch(
                        safe_headers, now_epoch=observed_at_epoch,
                    )
                self._rate_limits[limit_key] = snapshot

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            groups = [dict(value) for value in self._groups.values()]
            rate_limits = [
                {"credential_kind": scope, "resource_class": resource_class, **dict(values)}
                for (scope, resource_class), values in self._rate_limits.items()
            ]
            return {
                "schema_version": 4,
                "generated_at_epoch": int(time.time()),
                "operation": self.operation,
                "operation_variant": self.operation_variant,
                "capability_id": self.capability_id,
                "request_count": self._request_count,
                "elapsed_ms": self._elapsed_ms,
                "groups": sorted(
                    groups,
                    key=lambda item: (
                        item["credential_kind"], item["api_family"], item["route_family"],
                        item["method"], item["status_class"], item["resource_class"], item["rate_limit_resource"],
                    ),
                ),
                "rate_limits": sorted(
                    rate_limits, key=lambda item: (item["credential_kind"], item["resource_class"])
                ),
            }

    def render_markdown(self) -> str:
        data = self.snapshot()
        lines = [
            "### GitHub API usage",
            f"- Operation: `{data['operation']}` ({data['capability_id']}) / variant `{data['operation_variant']}`",
            f"- HTTP attempts: {data['request_count']}",
            f"- Aggregate elapsed time: {data['elapsed_ms']} ms",
            "",
            "| Credential | API | Method | Route family | Status | Resource class | Resource | Calls | Elapsed ms | Observed cost units |",
            "|---|---|---|---|---|---|---|---:|---:|---:|",
        ]
        for item in data["groups"]:
            lines.append(
                "| {credential_kind} | {api_family} | {method} | {route_family} | "
                "{status_class} | {resource_class} | {rate_limit_resource} | {count} | {elapsed_ms} | "
                "{observed_cost_units} |".format(**item)
            )
        if not data["groups"]:
            lines.append("| — | — | — | — | — | — | — | 0 | 0 | 0 |")
        if data["rate_limits"]:
            lines.extend(["", "| Credential | Resource class | Resource | Limit | Remaining | Reset (UTC epoch) | Retry-After | Observed at (UTC epoch) |",
                          "|---|---|---|---:|---:|---:|---:|---:|"])
            for item in data["rate_limits"]:
                lines.append(
                    f"| {item['credential_kind']} | {item['resource_class']} | {item['resource']} | "
                    f"{item.get('limit', '—')} | {item.get('remaining', '—')} | "
                    f"{item.get('reset', '—')} | {item.get('retry-after', '—')} | "
                    f"{item.get('observed_at_epoch', '—')} |"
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
