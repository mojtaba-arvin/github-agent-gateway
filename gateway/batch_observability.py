"""Validate and aggregate sanitized API usage evidence for Gateway Batch v1."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Any, Iterable


class BatchUsageError(ValueError):
    """A per-subrequest API usage snapshot is incomplete or unsafe."""


def _integer(value: Any, field: str) -> int:
    if type(value) is not int or value < 0:
        raise BatchUsageError(f"{field} must be a non-negative integer")
    return value


def _text(value: Any, field: str, *, maximum: int = 128) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum or any(ord(char) < 32 for char in value):
        raise BatchUsageError(f"{field} must be bounded text")
    return value


def canonical_digest(value: dict[str, Any]) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def normalize_api_usage_snapshot(value: Any, *, expected_operation: str) -> dict[str, Any]:
    """Keep only the schema-v4 aggregate allowlist; never persist raw URLs or headers."""
    if not isinstance(value, dict) or value.get("schema_version") != 4:
        raise BatchUsageError("API usage snapshot schema version is unsupported")
    if value.get("operation") != expected_operation:
        raise BatchUsageError("API usage snapshot operation does not match the subrequest")
    operation_variant = _text(value.get("operation_variant"), "operation_variant", maximum=64)
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", operation_variant):
        raise BatchUsageError("API usage operation variant is invalid")
    capability_id = _text(value.get("capability_id"), "capability_id", maximum=64)
    request_count = _integer(value.get("request_count"), "request_count")
    elapsed_ms = _integer(value.get("elapsed_ms"), "elapsed_ms")
    raw_groups = value.get("groups")
    raw_limits = value.get("rate_limits")
    if not isinstance(raw_groups, list) or len(raw_groups) > 100:
        raise BatchUsageError("API usage groups are incomplete or exceed their bound")
    if not isinstance(raw_limits, list) or len(raw_limits) > 100:
        raise BatchUsageError("API usage rate-limit snapshots are incomplete or exceed their bound")

    groups = []
    group_keys = set()
    for raw in raw_groups:
        if not isinstance(raw, dict):
            raise BatchUsageError("API usage group is malformed")
        group = {
            "credential_kind": _text(raw.get("credential_kind"), "credential_kind", maximum=32),
            "api_family": _text(raw.get("api_family"), "api_family", maximum=16),
            "method": _text(raw.get("method"), "method", maximum=12),
            "route_family": _text(raw.get("route_family"), "route_family", maximum=128),
            "status_class": _text(raw.get("status_class"), "status_class", maximum=16),
            "rate_limit_resource": _text(raw.get("rate_limit_resource"), "rate_limit_resource", maximum=32),
            "resource_class": _text(raw.get("resource_class"), "resource_class", maximum=32),
            "secondary_rate_limit": raw.get("secondary_rate_limit"),
            "count": _integer(raw.get("count"), "group.count"),
            "elapsed_ms": _integer(raw.get("elapsed_ms"), "group.elapsed_ms"),
            "observed_cost_units": _integer(raw.get("observed_cost_units"), "group.observed_cost_units"),
            "cost_units_known_count": _integer(raw.get("cost_units_known_count"), "group.cost_units_known_count"),
        }
        if type(group["secondary_rate_limit"]) is not bool:
            raise BatchUsageError("group.secondary_rate_limit must be boolean")
        if "rate_limit_cost" in raw:
            group["rate_limit_cost"] = _integer(raw["rate_limit_cost"], "group.rate_limit_cost")
        key = tuple(group[field] for field in (
            "credential_kind", "api_family", "method", "route_family",
            "status_class", "rate_limit_resource", "resource_class",
        ))
        if key in group_keys:
            raise BatchUsageError("API usage contains duplicate aggregate groups")
        group_keys.add(key)
        groups.append(group)

    rate_limits = []
    limit_keys = set()
    allowed_limit_fields = {
        "credential_kind", "resource_class", "resource", "observed_at_epoch",
        "limit", "remaining", "reset", "used", "remaining_units", "reset_at_epoch",
        "secondary_rate_limit", "retry_after_epoch",
    }
    for raw in raw_limits:
        if not isinstance(raw, dict):
            raise BatchUsageError("API rate-limit snapshot is malformed")
        if set(raw) - allowed_limit_fields:
            raise BatchUsageError("API rate-limit snapshot contains a non-allowlisted field")
        item = {
            "credential_kind": _text(raw.get("credential_kind"), "rate_limit.credential_kind", maximum=32),
            "resource_class": _text(raw.get("resource_class"), "rate_limit.resource_class", maximum=32),
            "resource": _text(raw.get("resource"), "rate_limit.resource", maximum=32),
            "observed_at_epoch": _integer(raw.get("observed_at_epoch"), "rate_limit.observed_at_epoch"),
            "secondary_rate_limit": raw.get("secondary_rate_limit", False),
        }
        if type(item["secondary_rate_limit"]) is not bool:
            raise BatchUsageError("rate_limit.secondary_rate_limit must be boolean")
        for field in ("limit", "remaining", "reset", "used"):
            if field in raw:
                value_field = raw[field]
                if not isinstance(value_field, (str, int)) or isinstance(value_field, bool) or len(str(value_field)) > 32:
                    raise BatchUsageError(f"rate_limit.{field} is invalid")
                item[field] = value_field
        for field in ("remaining_units", "reset_at_epoch", "retry_after_epoch"):
            if field in raw:
                item[field] = _integer(raw[field], f"rate_limit.{field}")
        key = (item["credential_kind"], item["resource_class"])
        if key in limit_keys:
            raise BatchUsageError("API usage contains duplicate rate-limit scopes")
        limit_keys.add(key)
        rate_limits.append(item)

    return {
        "schema_version": 4,
        "operation": expected_operation,
        "operation_variant": operation_variant,
        "capability_id": capability_id,
        "request_count": request_count,
        "elapsed_ms": elapsed_ms,
        "groups": sorted(groups, key=lambda item: (
            item["credential_kind"], item["api_family"], item["route_family"],
            item["method"], item["status_class"], item["resource_class"], item["rate_limit_resource"],
        )),
        "rate_limits": sorted(rate_limits, key=lambda item: (
            item["credential_kind"], item["resource_class"],
        )),
    }


def end_to_end_capacity_qualification(
    *,
    admitted_at: Any,
    terminal_state_readback_at: Any,
    logical_request_count: int,
    telemetry_complete: bool,
    succeeded_count: int,
    failed_count: int,
    unresolved_count: int,
    secondary_rate_limit_observed: bool,
) -> dict[str, Any]:
    """Qualify 100 logical requests/minute over durable admission-to-readback wall time."""
    logical_count = _integer(logical_request_count, "logical_request_count")
    succeeded = _integer(succeeded_count, "succeeded_count")
    failed = _integer(failed_count, "failed_count")
    unresolved = _integer(unresolved_count, "unresolved_count")
    if type(telemetry_complete) is not bool or type(secondary_rate_limit_observed) is not bool:
        raise BatchUsageError("capacity qualification evidence flags must be boolean")

    reasons: list[str] = []
    elapsed_ms = None
    observed_rate = None
    if not isinstance(admitted_at, str) or not admitted_at or not isinstance(terminal_state_readback_at, str) or not terminal_state_readback_at:
        reasons.append("ADMISSION_OR_READBACK_TIMESTAMP_MISSING")
    else:
        try:
            admitted = datetime.fromisoformat(admitted_at.replace("Z", "+00:00"))
            readback = datetime.fromisoformat(terminal_state_readback_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise BatchUsageError("capacity qualification timestamps must be ISO-8601") from exc
        if admitted.tzinfo is None or readback.tzinfo is None:
            raise BatchUsageError("capacity qualification timestamps must include a timezone")
        elapsed_ms = int((readback - admitted).total_seconds() * 1000)
        if elapsed_ms < 0:
            raise BatchUsageError("terminal state read-back cannot precede durable admission")
        raw_rate = (logical_count * 60_000) / elapsed_ms if elapsed_ms > 0 else 0.0
        observed_rate = round(raw_rate, 2)

    if logical_count < 100:
        reasons.append("COHORT_BELOW_100_LOGICAL_REQUESTS")
    if elapsed_ms is None or elapsed_ms <= 0 or logical_count * 60_000 < 100 * elapsed_ms:
        reasons.append("END_TO_END_RATE_BELOW_100_PER_MINUTE")
    if not telemetry_complete:
        reasons.append("API_TELEMETRY_INCOMPLETE")
    if secondary_rate_limit_observed:
        reasons.append("SECONDARY_RATE_LIMIT_OBSERVED")
    if succeeded != logical_count or failed != 0 or unresolved != 0:
        reasons.append("TERMINAL_OUTCOMES_INCOMPLETE")

    return {
        "end_to_end_elapsed_ms": elapsed_ms,
        "observed_requests_per_minute": observed_rate,
        "capacity_qualified": not reasons,
        "capacity_qualification_reasons": reasons,
    }


def aggregate_api_usage(
    snapshots: Iterable[dict[str, Any]],
    *,
    logical_request_count: int,
    missing_usage_count: int = 0,
) -> dict[str, Any]:
    """Aggregate only validated per-request snapshots by resource and route family."""
    logical_count = _integer(logical_request_count, "logical_request_count")
    missing_count = _integer(missing_usage_count, "missing_usage_count")
    grouped: dict[tuple[str, ...], dict[str, Any]] = {}
    latest_limits: dict[tuple[str, str], dict[str, Any]] = {}
    request_count = 0
    elapsed_ms = 0
    snapshot_count = 0
    zero_request_snapshots = 0
    operation = ""
    for snapshot in snapshots:
        if not isinstance(snapshot, dict) or snapshot.get("schema_version") != 4:
            raise BatchUsageError("cannot aggregate an unvalidated API usage snapshot")
        if operation and snapshot.get("operation") != operation:
            raise BatchUsageError("batch API usage mixes operation types")
        operation = snapshot.get("operation", "")
        snapshot_count += 1
        request_count += _integer(snapshot.get("request_count"), "snapshot.request_count")
        elapsed_ms += _integer(snapshot.get("elapsed_ms"), "snapshot.elapsed_ms")
        if snapshot.get("request_count") == 0:
            zero_request_snapshots += 1
        for group in snapshot.get("groups", []):
            key = tuple(group[field] for field in (
                "credential_kind", "api_family", "method", "route_family",
                "status_class", "rate_limit_resource", "resource_class",
            ))
            current = grouped.setdefault(key, {
                **{field: group[field] for field in (
                    "credential_kind", "api_family", "method", "route_family",
                    "status_class", "rate_limit_resource", "resource_class",
                )},
                "secondary_rate_limit": False,
                "count": 0,
                "elapsed_ms": 0,
                "observed_cost_units": 0,
                "cost_units_known_count": 0,
                "rate_limit_cost": 0,
            })
            current["secondary_rate_limit"] = current["secondary_rate_limit"] or group["secondary_rate_limit"]
            for field in ("count", "elapsed_ms", "observed_cost_units", "cost_units_known_count", "rate_limit_cost"):
                current[field] += group.get(field, 0)
        for limit in snapshot.get("rate_limits", []):
            key = (limit["credential_kind"], limit["resource_class"])
            previous = latest_limits.get(key)
            if previous is None or limit["observed_at_epoch"] >= previous["observed_at_epoch"]:
                latest_limits[key] = dict(limit)

    if snapshot_count + missing_count != logical_count:
        raise BatchUsageError("API usage snapshot and missing counts do not reconcile")
    groups = sorted(grouped.values(), key=lambda item: (
        item["credential_kind"], item["api_family"], item["route_family"],
        item["method"], item["status_class"], item["resource_class"], item["rate_limit_resource"],
    ))
    return {
        "schema_version": 1,
        "operation": operation or "rest.repository.metadata.get",
        "logical_request_count": logical_count,
        "usage_snapshot_count": snapshot_count,
        "missing_usage_count": missing_count,
        "zero_request_snapshot_count": zero_request_snapshots,
        "request_count": request_count,
        "elapsed_ms": elapsed_ms,
        "elapsed_ms_semantics": "sum_of_per_request_http_elapsed_ms_not_wall_clock",
        "groups": groups,
        "rate_limits": sorted(latest_limits.values(), key=lambda item: (
            item["credential_kind"], item["resource_class"],
        )),
        "telemetry_complete": missing_count == 0 and zero_request_snapshots == 0 and snapshot_count == logical_count,
        "secondary_rate_limit_observed": (
            any(group["secondary_rate_limit"] for group in groups)
            or any(limit["secondary_rate_limit"] for limit in latest_limits.values())
        ),
    }
