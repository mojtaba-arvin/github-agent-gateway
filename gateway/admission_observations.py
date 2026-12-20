"""Bounded, privacy-preserving aggregation of installation API usage artifacts."""
from __future__ import annotations

from collections import defaultdict
from math import ceil
import re
from typing import Any, Mapping, Sequence

from .admission import (
    AdmissionPolicy,
    CapacityState,
    RequestDemand,
    ResourceBudget,
    ResourceClass,
    priority_for_operation,
    select_admissions,
)

MAX_USAGE_SNAPSHOTS = 100
MIN_COST_SAMPLES_FOR_PERCENTILES = 5
MAX_SHADOW_CANDIDATES = 100
VALID_CREDENTIAL_KINDS = frozenset({"installation"})
RESOURCE_CLASS_NAMES = frozenset(item.value for item in ResourceClass)
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
OPERATION_PATTERN = re.compile(r"^[a-z0-9._-]{1,128}$")
OPERATION_VARIANT_PATTERN = re.compile(r"^[a-z0-9._-]{1,64}$")
TARGET_ID_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")


def _integer(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _percentile(values: Sequence[int], percentile: float) -> int:
    if not values or not 0 < percentile <= 1:
        raise ValueError("percentile requires samples and a value in (0, 1]")
    ordered = sorted(values)
    return ordered[max(0, ceil(percentile * len(ordered)) - 1)]


def aggregate_usage_snapshots(
    snapshots: Sequence[Any],
    *,
    now_epoch: int,
    snapshot_max_age_seconds: int,
    cost_sample_max_age_seconds: int,
    max_snapshots: int = MAX_USAGE_SNAPSHOTS,
    min_cost_samples: int = MIN_COST_SAMPLES_FOR_PERCENTILES,
) -> dict[str, Any]:
    """Aggregate sanitized schema-v4 artifacts without network access or side effects."""
    if type(now_epoch) is not int or now_epoch < 0:
        raise ValueError("now_epoch must be a non-negative integer")
    if type(snapshot_max_age_seconds) is not int or snapshot_max_age_seconds < 1:
        raise ValueError("snapshot max age must be a positive integer")
    if type(cost_sample_max_age_seconds) is not int or cost_sample_max_age_seconds < 1:
        raise ValueError("cost sample max age must be a positive integer")
    if type(max_snapshots) is not int or max_snapshots < 1 or len(snapshots) > max_snapshots:
        raise ValueError("usage snapshot count exceeds the configured bound")
    if type(min_cost_samples) is not int or min_cost_samples < 1:
        raise ValueError("minimum cost sample count must be positive")

    cost_samples: dict[tuple[str, str, str], list[int]] = defaultdict(list)
    operation_resources: dict[tuple[str, str], set[str]] = defaultdict(set)
    latest_budgets: dict[str, dict[str, Any]] = {}
    latest_secondary: dict[str, Any] | None = None
    invalid_artifacts = 0
    non_installation_groups_skipped = 0
    non_installation_rate_limit_snapshots_skipped = 0
    stale_rate_limit_snapshots = 0
    future_rate_limit_snapshots = 0
    unknown_resource_snapshots = 0
    stale_cost_artifacts = 0
    future_cost_artifacts = 0
    valid_artifacts = 0

    for snapshot in snapshots:
        if (
            not isinstance(snapshot, dict)
            or snapshot.get("schema_version") != 4
            or not isinstance(snapshot.get("operation"), str)
            or not OPERATION_PATTERN.fullmatch(snapshot["operation"])
            or not isinstance(snapshot.get("operation_variant"), str)
            or not OPERATION_VARIANT_PATTERN.fullmatch(snapshot["operation_variant"])
            or _integer(snapshot.get("generated_at_epoch")) is None
            or not isinstance(snapshot.get("groups"), list)
            or not isinstance(snapshot.get("rate_limits"), list)
        ):
            invalid_artifacts += 1
            continue
        operation = snapshot["operation"]
        operation_variant = snapshot["operation_variant"]
        generated_at = snapshot["generated_at_epoch"]
        valid_artifacts += 1
        cost_sample_eligible = True
        if generated_at > now_epoch:
            future_cost_artifacts += 1
            cost_sample_eligible = False
        elif now_epoch - generated_at > cost_sample_max_age_seconds:
            stale_cost_artifacts += 1
            cost_sample_eligible = False
        artifact_costs: dict[str, int] = defaultdict(int)
        artifact_cost_known: set[str] = set()
        artifact_cost_unknown: set[str] = set()

        for group in snapshot["groups"]:
            if not isinstance(group, dict):
                continue
            if group.get("credential_kind") not in VALID_CREDENTIAL_KINDS:
                non_installation_groups_skipped += 1
                continue
            resource_class = group.get("resource_class")
            if resource_class not in RESOURCE_CLASS_NAMES:
                unknown_resource_snapshots += 1
                continue
            if resource_class == ResourceClass.SECONDARY.value:
                continue
            operation_resources[(operation, operation_variant)].add(resource_class)
            observed_cost = _integer(group.get("observed_cost_units"))
            known_count = _integer(group.get("cost_units_known_count"))
            if observed_cost is not None and known_count is not None and known_count > 0:
                artifact_costs[resource_class] += observed_cost
                artifact_cost_known.add(resource_class)
            else:
                artifact_cost_unknown.add(resource_class)

        if cost_sample_eligible:
            for resource_class in artifact_cost_known - artifact_cost_unknown:
                cost_samples[(operation, operation_variant, resource_class)].append(artifact_costs[resource_class])

        for rate_limit in snapshot["rate_limits"]:
            if not isinstance(rate_limit, dict):
                continue
            if rate_limit.get("credential_kind") != "installation":
                non_installation_rate_limit_snapshots_skipped += 1
                continue
            resource_class = rate_limit.get("resource_class")
            if resource_class not in RESOURCE_CLASS_NAMES:
                unknown_resource_snapshots += 1
                continue
            observed_at = _integer(rate_limit.get("observed_at_epoch"))
            if observed_at is None:
                invalid_artifacts += 1
                continue
            if observed_at > now_epoch:
                future_rate_limit_snapshots += 1
                continue
            if now_epoch - observed_at > snapshot_max_age_seconds:
                stale_rate_limit_snapshots += 1
                continue

            candidate = {
                "resource_class": resource_class,
                "observed_at_epoch": observed_at,
                "remaining_units": _integer(rate_limit.get("remaining_units")),
                "reset_at_epoch": _integer(rate_limit.get("reset_at_epoch")),
                "retry_after_epoch": _integer(rate_limit.get("retry_after_epoch")),
                "source_operation": operation,
                "source_operation_variant": operation_variant,
                "source_capability_id": (
                    str(snapshot.get("capability_id") or "")[:80]
                    if re.fullmatch(r"[A-Za-z0-9._-]{1,80}", str(snapshot.get("capability_id") or ""))
                    else ""
                ),
            }
            if resource_class == ResourceClass.SECONDARY.value:
                if latest_secondary is None or (
                    observed_at, operation, operation_variant, candidate["source_capability_id"]
                ) > (
                    latest_secondary["observed_at_epoch"],
                    latest_secondary["source_operation"],
                    latest_secondary["source_operation_variant"],
                    latest_secondary["source_capability_id"],
                ):
                    latest_secondary = candidate
                continue

            current = latest_budgets.get(resource_class)
            if current is None or (
                observed_at, operation, operation_variant, candidate["source_capability_id"]
            ) > (
                current["observed_at_epoch"],
                current["source_operation"],
                current["source_operation_variant"],
                current["source_capability_id"],
            ):
                latest_budgets[resource_class] = candidate

    operation_costs: list[dict[str, Any]] = []
    for (operation, operation_variant), resource_classes in sorted(operation_resources.items()):
        for resource_class in sorted(resource_classes):
            values = cost_samples.get((operation, operation_variant, resource_class), [])
            sample_count = len(values)
            enough_samples = sample_count >= min_cost_samples
            operation_costs.append({
                "operation": operation,
                "operation_variant": operation_variant,
                "resource_class": resource_class,
                "sample_count": sample_count,
                "observed_cost_units_total": sum(values),
                "p50_cost_units": _percentile(values, 0.50) if enough_samples else None,
                "p95_cost_units": _percentile(values, 0.95) if enough_samples else None,
                "sample_status": "ready" if enough_samples else "insufficient_samples",
            })

    secondary_cooldown = None
    if latest_secondary is not None:
        retry_at = latest_secondary.get("retry_after_epoch")
        if type(retry_at) is int and retry_at > now_epoch:
            secondary_cooldown = retry_at

    return {
        "schema_version": 1,
        "generated_at_epoch": now_epoch,
        "artifacts_considered": len(snapshots),
        "artifacts_valid": valid_artifacts,
        "artifacts_invalid": invalid_artifacts,
        "non_installation_groups_skipped": non_installation_groups_skipped,
        "non_installation_rate_limit_snapshots_skipped": non_installation_rate_limit_snapshots_skipped,
        "stale_rate_limit_snapshots": stale_rate_limit_snapshots,
        "future_rate_limit_snapshots": future_rate_limit_snapshots,
        "unknown_resource_snapshots": unknown_resource_snapshots,
        "stale_cost_artifacts": stale_cost_artifacts,
        "future_cost_artifacts": future_cost_artifacts,
        "cost_sample_window_seconds": cost_sample_max_age_seconds,
        "operation_costs": operation_costs,
        "resource_budgets": [latest_budgets[key] for key in sorted(latest_budgets)],
        "secondary_cooldown_until_epoch": secondary_cooldown,
        "policy_configured": False,
        "shadow_decisions_enabled": False,
    }


def policy_from_mapping(value: Mapping[str, Any]) -> AdmissionPolicy:
    if not isinstance(value, Mapping):
        raise ValueError("admission policy configuration must be an object")
    reserves = value.get("resource_reserve_units")
    if not isinstance(reserves, Mapping):
        raise ValueError("resource_reserve_units must be an object")
    try:
        resource_reserves = {
            ResourceClass(key): amount
            for key, amount in reserves.items()
        }
        return AdmissionPolicy(
            max_in_flight=value["max_in_flight"],
            reserved_recovery_slots=value["reserved_recovery_slots"],
            aging_interval_seconds=value["aging_interval_seconds"],
            snapshot_max_age_seconds=value["snapshot_max_age_seconds"],
            resource_reserve_units=resource_reserves,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("admission policy configuration is incomplete or invalid") from exc


def build_shadow_decisions(
    aggregate: Mapping[str, Any],
    candidates: Mapping[str, Any],
    policy: AdmissionPolicy,
    *,
    now_epoch: int,
) -> list[dict[str, Any]]:
    """Evaluate sanitized queued candidates without mutating or dispatching anything."""
    if not isinstance(aggregate, Mapping) or aggregate.get("schema_version") != 1:
        raise ValueError("aggregate snapshot does not match schema version 1")
    if not isinstance(candidates, Mapping) or candidates.get("schema_version") != 1:
        raise ValueError("candidate snapshot does not match schema version 1")
    raw_requests = candidates.get("requests")
    if not isinstance(raw_requests, list) or len(raw_requests) > MAX_SHADOW_CANDIDATES:
        raise ValueError("candidate snapshot requests must be a bounded array")
    candidate_observed_at = _integer(candidates.get("observed_at_epoch"))
    candidate_freshness_reason = None
    if candidate_observed_at is None:
        candidate_freshness_reason = "candidate_snapshot_timestamp_invalid"
    elif candidate_observed_at > now_epoch:
        candidate_freshness_reason = "candidate_snapshot_future"
    elif now_epoch - candidate_observed_at > policy.snapshot_max_age_seconds:
        candidate_freshness_reason = "candidate_snapshot_stale"
    if candidate_freshness_reason:
        return [
            {
                "request_id": item["request_id"],
                "status": "not_evaluated",
                "reason": candidate_freshness_reason,
            }
            for item in raw_requests
            if isinstance(item, dict)
            and isinstance(item.get("request_id"), str)
            and REQUEST_ID_PATTERN.fullmatch(item["request_id"])
        ]
    for flag in ("active_requests_truncated", "requests_truncated"):
        if flag in candidates and type(candidates[flag]) is not bool:
            raise ValueError("candidate snapshot truncation flags must be booleans")

    operation_cost_records = aggregate.get("operation_costs", [])
    budget_records = aggregate.get("resource_budgets", [])
    if not isinstance(operation_cost_records, list) or not isinstance(budget_records, list):
        raise ValueError("aggregate cost and budget collections must be arrays")
    operation_records: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for item in operation_cost_records:
        if (
            isinstance(item, dict)
            and isinstance(item.get("operation"), str)
            and isinstance(item.get("operation_variant"), str)
            and OPERATION_VARIANT_PATTERN.fullmatch(item["operation_variant"])
        ):
            operation_records[(item["operation"], item["operation_variant"])].append(item)
    costs_by_operation: dict[tuple[str, str], dict[ResourceClass, int]] = {}
    for operation_key, records in operation_records.items():
        resource_costs: dict[ResourceClass, int] = {}
        complete = bool(records)
        for item in records:
            try:
                resource = ResourceClass(item.get("resource_class"))
            except (TypeError, ValueError):
                complete = False
                break
            cost = item.get("p95_cost_units")
            if (
                resource == ResourceClass.SECONDARY
                or item.get("sample_status") != "ready"
                or type(cost) is not int or cost < 1
                or resource in resource_costs
            ):
                complete = False
                break
            resource_costs[resource] = cost
        if complete and resource_costs:
            costs_by_operation[operation_key] = resource_costs
    budgets: dict[ResourceClass, ResourceBudget] = {}
    for item in budget_records:
        if not isinstance(item, dict):
            continue
        try:
            resource = ResourceClass(item["resource_class"])
        except (KeyError, ValueError):
            continue
        budgets[resource] = ResourceBudget(
            resource_class=resource,
            remaining_units=item.get("remaining_units"),
            observed_at_epoch=item["observed_at_epoch"],
            reset_at_epoch=item.get("reset_at_epoch"),
            retry_after_epoch=item.get("retry_after_epoch"),
        )

    active_costs: dict[ResourceClass, int] = defaultdict(int)
    active_targets: list[str] = []
    active_costs_complete = not (
        candidates.get("active_requests_truncated") is True
        or candidates.get("requests_truncated") is True
    )
    active_cost_failure_reason = (
        "candidate_snapshot_truncated" if not active_costs_complete else "active_cost_samples_insufficient"
    )
    if "active_requests" in candidates:
        raw_active_requests = candidates.get("active_requests")
        if not isinstance(raw_active_requests, list) or len(raw_active_requests) > MAX_SHADOW_CANDIDATES:
            raise ValueError("active request snapshot must be a bounded array")
        active_count = len(raw_active_requests)
        seen_active_ids: set[str] = set()
        for active in raw_active_requests:
            if not isinstance(active, dict):
                raise ValueError("active request entry is malformed")
            active_id = active.get("request_id")
            active_operation = active.get("operation")
            active_variant = active.get("operation_variant")
            target_id = active.get("target_id")
            if (
                not isinstance(active_id, str) or not REQUEST_ID_PATTERN.fullmatch(active_id)
                or active_id in seen_active_ids
                or not isinstance(active_operation, str) or not OPERATION_PATTERN.fullmatch(active_operation)
                or not isinstance(active_variant, str) or not OPERATION_VARIANT_PATTERN.fullmatch(active_variant)
                or not isinstance(target_id, str) or not TARGET_ID_PATTERN.fullmatch(target_id)
                or type(active.get("mutates_target")) is not bool
            ):
                raise ValueError("active request identity or mutation metadata is invalid")
            seen_active_ids.add(active_id)
            active_operation_costs = costs_by_operation.get((active_operation, active_variant))
            if not active_operation_costs:
                active_costs_complete = False
                continue
            for resource_class, cost in active_operation_costs.items():
                active_costs[resource_class] += cost
            if active["mutates_target"]:
                active_targets.append(target_id)
    else:
        active_costs_raw = candidates.get("active_cost_by_resource", {})
        if not isinstance(active_costs_raw, Mapping):
            raise ValueError("active_cost_by_resource must be an object")
        try:
            active_costs = {
                ResourceClass(key): value for key, value in active_costs_raw.items()
            }
        except (TypeError, ValueError) as exc:
            raise ValueError("active resource cost contains an unknown resource class") from exc
        active_targets = candidates.get("active_mutations_by_target", [])
        if not isinstance(active_targets, list) or any(
            not isinstance(item, str) or not TARGET_ID_PATTERN.fullmatch(item)
            for item in active_targets
        ):
            raise ValueError("active mutation targets must be hashed opaque identifiers")
        active_count = _integer(candidates.get("active_in_flight_total"))
        if active_count is None:
            raise ValueError("active in-flight count is invalid")

    demand_by_id: dict[str, RequestDemand] = {}
    unevaluated: dict[str, dict[str, Any]] = {}
    seen_request_ids: set[str] = set()
    variants_by_id: dict[str, str] = {}
    for raw in raw_requests:
        if not isinstance(raw, dict):
            continue
        request_id = raw.get("request_id")
        operation = raw.get("operation")
        operation_variant = raw.get("operation_variant")
        if (
            not isinstance(request_id, str) or not REQUEST_ID_PATTERN.fullmatch(request_id)
            or not isinstance(operation, str) or not OPERATION_PATTERN.fullmatch(operation)
            or not isinstance(operation_variant, str)
            or not OPERATION_VARIANT_PATTERN.fullmatch(operation_variant)
        ):
            continue
        if request_id in seen_request_ids:
            raise ValueError("candidate request IDs must be unique")
        seen_request_ids.add(request_id)
        variants_by_id[request_id] = operation_variant
        if not active_costs_complete:
            unevaluated[request_id] = {
                "request_id": request_id,
                "status": "not_evaluated",
                "reason": active_cost_failure_reason,
            }
            continue
        resource_costs = costs_by_operation.get((operation, operation_variant))
        if not resource_costs:
            unevaluated[request_id] = {
                "request_id": request_id,
                "status": "not_evaluated",
                "reason": "insufficient_cost_samples",
            }
            continue
        ordered_costs = tuple(sorted(resource_costs.items(), key=lambda item: item[0].value))
        resource, estimated_cost = ordered_costs[0]
        target_id = raw.get("target_id")
        if not isinstance(target_id, str) or not TARGET_ID_PATTERN.fullmatch(target_id):
            unevaluated[request_id] = {
                "request_id": request_id,
                "status": "not_evaluated",
                "reason": "missing_or_unhashed_target_id",
            }
            continue
        admitted_at = _integer(raw.get("admitted_at_epoch"))
        due_at = _integer(raw.get("due_at_epoch", 0))
        if admitted_at is None or due_at is None:
            unevaluated[request_id] = {
                "request_id": request_id,
                "status": "not_evaluated",
                "reason": "invalid_request_timestamps",
            }
            continue
        if type(raw.get("mutates_target")) is not bool:
            unevaluated[request_id] = {
                "request_id": request_id,
                "status": "not_evaluated",
                "reason": "missing_mutation_classification",
            }
            continue
        if any(
            key in raw and type(raw[key]) is not bool
            for key in ("graphql_mutation", "is_apply")
        ):
            unevaluated[request_id] = {
                "request_id": request_id,
                "status": "not_evaluated",
                "reason": "invalid_trusted_classification",
            }
            continue
        if operation == "graphql.request" and type(raw.get("graphql_mutation")) is not bool:
            unevaluated[request_id] = {
                "request_id": request_id,
                "status": "not_evaluated",
                "reason": "missing_graphql_mutation_classification",
            }
            continue
        if operation in {"bootstrap.adoption", "bootstrap.self_adoption"} and type(raw.get("is_apply")) is not bool:
            unevaluated[request_id] = {
                "request_id": request_id,
                "status": "not_evaluated",
                "reason": "missing_bootstrap_apply_classification",
            }
            continue
        graphql_mutation = raw.get("graphql_mutation") is True
        is_apply = raw.get("is_apply") is True
        priority = priority_for_operation(
            operation, graphql_mutation=graphql_mutation, is_apply=is_apply,
        )
        demand_by_id[request_id] = RequestDemand(
            request_id=request_id,
            operation=operation,
            target_repository=target_id,
            resource_class=resource,
            priority_class=priority,
            admitted_at_epoch=admitted_at,
            estimated_cost_units=estimated_cost,
            mutates_target=raw["mutates_target"],
            due_at_epoch=due_at,
            graphql_mutation=graphql_mutation,
            is_apply=is_apply,
            resource_costs=ordered_costs,
        )

    capacity = CapacityState(
        budgets=budgets,
        active_in_flight_total=active_count,
        active_cost_by_resource=active_costs,
        active_mutations_by_target=frozenset(active_targets),
        secondary_cooldown_until_epoch=_integer(aggregate.get("secondary_cooldown_until_epoch")),
    )
    decisions = select_admissions(
        list(demand_by_id.values()), policy, capacity, now_epoch=now_epoch,
    )
    rendered = {
        item.request_id: {
            "request_id": item.request_id,
            "operation_variant": variants_by_id[item.request_id],
            "status": "admitted" if item.admitted else "deferred",
            "reason": item.reason,
            "resource_class": item.resource_class.value,
            "priority_class": item.priority_class.name.lower(),
            "effective_priority": item.effective_priority,
            "retry_at_epoch": item.retry_at_epoch,
            "resource_costs": [
                {"resource_class": resource.value, "cost_units": cost}
                for resource, cost in item.resource_costs
            ],
            "blocked_resource_class": (
                item.blocked_resource_class.value if item.blocked_resource_class else None
            ),
        }
        for item in decisions
    }
    rendered.update(unevaluated)
    return [
        rendered[item["request_id"]]
        for item in raw_requests
        if isinstance(item, dict)
        and isinstance(item.get("request_id"), str)
        and item["request_id"] in rendered
    ]
