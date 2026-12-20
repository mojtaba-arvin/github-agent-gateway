"""Deterministic, evidence-configured admission policy for installation capacity.

This module is a pure policy engine. It does not mint tokens, perform network I/O,
or persist queue state. Production callers must supply measured policy values,
fresh resource snapshots, and durable request/lease state.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, IntEnum
from typing import Mapping, Sequence

from .api_contract import OPERATIONS


class ResourceClass(str, Enum):
    REST_CORE = "rest_core"
    GRAPHQL_POINTS = "graphql_points"
    SEARCH = "search"
    SECONDARY = "secondary"
    UPLOAD = "upload"
    UNKNOWN = "unknown"


class PriorityClass(IntEnum):
    RECOVERY = 0
    APPLY_RELEASE = 1
    BACKGROUND = 2


@dataclass(frozen=True)
class ResourceBudget:
    resource_class: ResourceClass
    remaining_units: int | None
    observed_at_epoch: int
    reset_at_epoch: int | None = None
    retry_after_epoch: int | None = None

    def __post_init__(self) -> None:
        if self.observed_at_epoch < 0:
            raise ValueError("resource snapshot observation time must be non-negative")
        if self.remaining_units is not None and self.remaining_units < 0:
            raise ValueError("resource remaining units must be non-negative")
        if self.reset_at_epoch is not None and self.reset_at_epoch < 0:
            raise ValueError("resource reset time must be non-negative")
        if self.retry_after_epoch is not None and self.retry_after_epoch < 0:
            raise ValueError("resource retry time must be non-negative")


@dataclass(frozen=True)
class AdmissionPolicy:
    """All numeric limits are required; callers must derive them from evidence."""

    max_in_flight: int
    reserved_recovery_slots: int
    aging_interval_seconds: int
    snapshot_max_age_seconds: int
    resource_reserve_units: Mapping[ResourceClass, int]

    def __post_init__(self) -> None:
        if self.max_in_flight < 1:
            raise ValueError("max_in_flight must be positive")
        if not 0 <= self.reserved_recovery_slots < self.max_in_flight:
            raise ValueError("reserved recovery slots must be within the global capacity")
        if self.aging_interval_seconds < 1:
            raise ValueError("aging interval must be positive")
        if self.snapshot_max_age_seconds < 1:
            raise ValueError("snapshot max age must be positive")
        missing = set(ResourceClass) - set(self.resource_reserve_units)
        if missing:
            raise ValueError("resource reserve configuration must cover every resource class")
        if any(type(value) is not int or value < 0 for value in self.resource_reserve_units.values()):
            raise ValueError("resource reserves must be non-negative integers")


@dataclass(frozen=True)
class RequestDemand:
    request_id: str
    operation: str
    target_repository: str
    resource_class: ResourceClass
    priority_class: PriorityClass
    admitted_at_epoch: int
    estimated_cost_units: int
    mutates_target: bool = True
    due_at_epoch: int = 0
    graphql_mutation: bool = False
    is_apply: bool = False
    resource_costs: tuple[tuple[ResourceClass, int], ...] | Mapping[ResourceClass, int] = ()

    def __post_init__(self) -> None:
        if not self.request_id or not self.operation or not self.target_repository:
            raise ValueError("request identity, operation, and target are required")
        if self.admitted_at_epoch < 0 or self.due_at_epoch < 0:
            raise ValueError("request timestamps must be non-negative")
        if self.estimated_cost_units < 1:
            raise ValueError("estimated resource cost must be positive")
        if not isinstance(self.resource_class, ResourceClass):
            raise ValueError("request resource class must be explicit")
        if not isinstance(self.priority_class, PriorityClass):
            raise ValueError("request priority class must be explicit")
        if self.resource_class == ResourceClass.SECONDARY:
            raise ValueError("secondary rate limits are represented by the global cooldown overlay")
        if self.priority_class != priority_for_operation(
            self.operation, graphql_mutation=self.graphql_mutation, is_apply=self.is_apply,
        ):
            raise ValueError("request priority must match the reviewed operation allowlist")
        if isinstance(self.resource_costs, Mapping):
            raw_costs = list(self.resource_costs.items())
        elif self.resource_costs:
            raw_costs = list(self.resource_costs)
        else:
            raw_costs = [(self.resource_class, self.estimated_cost_units)]
        normalized_costs: dict[ResourceClass, int] = {}
        for item in raw_costs:
            if not isinstance(item, (tuple, list)) or len(item) != 2:
                raise ValueError("resource costs must be resource/cost pairs")
            resource, cost = item
            if not isinstance(resource, ResourceClass) or resource == ResourceClass.SECONDARY:
                raise ValueError("request resource costs must use concrete resource buckets")
            if type(cost) is not int or cost < 1 or resource in normalized_costs:
                raise ValueError("resource costs must be unique positive integer amounts")
            normalized_costs[resource] = cost
        if not normalized_costs or normalized_costs.get(self.resource_class) != self.estimated_cost_units:
            raise ValueError("primary resource and estimated cost must match the resource-cost map")
        object.__setattr__(self, "resource_costs", tuple(sorted(normalized_costs.items(), key=lambda item: item[0].value)))


@dataclass(frozen=True)
class CapacityState:
    budgets: Mapping[ResourceClass, ResourceBudget]
    active_in_flight_total: int
    active_cost_by_resource: Mapping[ResourceClass, int]
    active_mutations_by_target: frozenset[str]
    secondary_cooldown_until_epoch: int | None = None

    def __post_init__(self) -> None:
        if self.active_in_flight_total < 0:
            raise ValueError("active in-flight count must be non-negative")
        if any(type(value) is not int or value < 0 for value in self.active_cost_by_resource.values()):
            raise ValueError("active resource cost must be non-negative integers")
        if any(key != value.resource_class for key, value in self.budgets.items()):
            raise ValueError("resource budget key must match its resource class")
        if self.secondary_cooldown_until_epoch is not None and self.secondary_cooldown_until_epoch < 0:
            raise ValueError("secondary cooldown time must be non-negative")


@dataclass(frozen=True)
class AdmissionDecision:
    request_id: str
    admitted: bool
    reason: str
    resource_class: ResourceClass
    priority_class: PriorityClass
    effective_priority: int
    retry_at_epoch: int | None = None
    resource_costs: tuple[tuple[ResourceClass, int], ...] = ()
    blocked_resource_class: ResourceClass | None = None


def resource_class_for_request(
    api_family: str,
    rate_limit_resource: str | None,
    *,
    secondary_rate_limit: bool = False,
) -> ResourceClass:
    """Classify provider resource signals without collapsing independent buckets."""
    if secondary_rate_limit:
        return ResourceClass.SECONDARY
    resource = str(rate_limit_resource or "").strip().casefold()
    family = str(api_family or "").strip().casefold()
    if family == "upload":
        return ResourceClass.UPLOAD
    if family == "graphql" or resource == "graphql":
        return ResourceClass.GRAPHQL_POINTS
    if resource == "search":
        return ResourceClass.SEARCH
    if resource == "core":
        return ResourceClass.REST_CORE
    if resource in {"code_scanning_upload", "dependency_snapshots"}:
        return ResourceClass.UPLOAD
    return ResourceClass.UNKNOWN


_RECOVERY_OPERATIONS = frozenset({
    "workflow.run.cancel",
    "gateway.queue.reconcile",
    "gateway.mutation.reconcile",
})
_APPLY_RELEASE_OPERATIONS = frozenset({
    "workflow.dispatch",
    "rest.pull_requests.update_branch",
    "rest.pull_requests.apply_artifact_patch",
    "rest.refs.create",
    "rest.refs.delete",
    "rest.request",
    "bootstrap.adoption.apply",
    "bootstrap.self_adoption.apply",
    "bootstrap.template_update.apply",
})


def priority_for_operation(
    operation: str, *, graphql_mutation: bool = False, is_apply: bool = False,
) -> PriorityClass:
    """Derive priority from the reviewed API registry, never request-supplied priority."""
    normalized = str(operation or "").strip().casefold()
    if normalized in _RECOVERY_OPERATIONS:
        return PriorityClass.RECOVERY
    if normalized in _APPLY_RELEASE_OPERATIONS or graphql_mutation or is_apply:
        return PriorityClass.APPLY_RELEASE
    spec = OPERATIONS.get(normalized)
    if spec is not None and any(permission == "write" for permission in spec.permissions.values()):
        return PriorityClass.APPLY_RELEASE
    return PriorityClass.BACKGROUND


def effective_priority(
    priority_class: PriorityClass,
    admitted_at_epoch: int,
    now_epoch: int,
    aging_interval_seconds: int,
) -> int:
    if not isinstance(priority_class, PriorityClass):
        raise ValueError("priority class must be explicit")
    if admitted_at_epoch < 0 or now_epoch < 0:
        raise ValueError("aging timestamps must be non-negative")
    if aging_interval_seconds < 1:
        raise ValueError("aging interval must be positive")
    age_seconds = max(0, now_epoch - admitted_at_epoch)
    promotions = age_seconds // aging_interval_seconds
    return max(int(PriorityClass.RECOVERY), int(priority_class) - promotions)


def _defer(
    request: RequestDemand,
    reason: str,
    effective: int,
    retry_at_epoch: int | None = None,
    blocked_resource_class: ResourceClass | None = None,
) -> AdmissionDecision:
    return AdmissionDecision(
        request_id=request.request_id,
        admitted=False,
        reason=reason,
        resource_class=request.resource_class,
        priority_class=request.priority_class,
        effective_priority=effective,
        retry_at_epoch=retry_at_epoch,
        resource_costs=request.resource_costs,
        blocked_resource_class=blocked_resource_class,
    )


def select_admissions(
    requests: Sequence[RequestDemand],
    policy: AdmissionPolicy,
    capacity: CapacityState,
    *,
    now_epoch: int,
) -> list[AdmissionDecision]:
    """Return a deterministic decision for every request in priority/fairness order.

    This function is intentionally side-effect free. The caller must persist each
    deferral/lease through the durable Issue queue and revalidate before Apply.
    """
    if now_epoch < 0:
        raise ValueError("current time must be non-negative")
    request_ids = [item.request_id for item in requests]
    if len(request_ids) != len(set(request_ids)):
        raise ValueError("request IDs must be unique within an admission batch")
    ordered = sorted(
        requests,
        key=lambda item: (
            effective_priority(
                item.priority_class, item.admitted_at_epoch, now_epoch,
                policy.aging_interval_seconds,
            ),
            item.admitted_at_epoch,
            item.request_id,
        ),
    )
    effective_by_id = {
        item.request_id: effective_priority(
            item.priority_class, item.admitted_at_epoch, now_epoch,
            policy.aging_interval_seconds,
        )
        for item in ordered
    }
    selected_cost: dict[ResourceClass, int] = {}
    busy_targets = set(capacity.active_mutations_by_target)
    selected_count = 0

    def recovery_is_actionable() -> bool:
        if capacity.secondary_cooldown_until_epoch is not None and capacity.secondary_cooldown_until_epoch > now_epoch:
            return False
        for candidate in ordered:
            if candidate.priority_class != PriorityClass.RECOVERY or candidate.due_at_epoch > now_epoch:
                continue
            if candidate.mutates_target and candidate.target_repository in busy_targets:
                continue
            actionable = True
            for resource_class, estimated_cost in candidate.resource_costs:
                budget = capacity.budgets.get(resource_class)
                if (
                    resource_class == ResourceClass.UNKNOWN
                    or budget is None
                    or budget.remaining_units is None
                    or budget.observed_at_epoch > now_epoch
                    or now_epoch - budget.observed_at_epoch > policy.snapshot_max_age_seconds
                    or (budget.retry_after_epoch is not None and budget.retry_after_epoch > now_epoch)
                ):
                    actionable = False
                    break
                available = budget.remaining_units - capacity.active_cost_by_resource.get(resource_class, 0)
                if available < estimated_cost:
                    actionable = False
                    break
            if actionable:
                return True
        return False

    recovery_waiting = recovery_is_actionable()
    decisions: list[AdmissionDecision] = []

    for request in ordered:
        effective = effective_by_id[request.request_id]
        if request.due_at_epoch > now_epoch:
            decisions.append(_defer(request, "not_due", effective, request.due_at_epoch))
            continue
        if (
            capacity.secondary_cooldown_until_epoch is not None
            and capacity.secondary_cooldown_until_epoch > now_epoch
        ):
            decisions.append(_defer(
                request, "secondary_rate_limit_cooldown", effective,
                capacity.secondary_cooldown_until_epoch,
            ))
            continue
        if request.mutates_target and request.target_repository in busy_targets:
            decisions.append(_defer(request, "target_mutation_already_in_flight", effective))
            continue
        if capacity.active_in_flight_total + selected_count >= policy.max_in_flight:
            decisions.append(_defer(request, "global_in_flight_capacity", effective))
            continue
        if (
            recovery_waiting
            and request.priority_class != PriorityClass.RECOVERY
            and capacity.active_in_flight_total + selected_count
            >= policy.max_in_flight - policy.reserved_recovery_slots
        ):
            decisions.append(_defer(request, "reserved_recovery_capacity", effective))
            continue

        resource_block: tuple[str, int | None, ResourceClass] | None = None
        for resource_class, estimated_cost in request.resource_costs:
            budget = capacity.budgets.get(resource_class)
            if resource_class == ResourceClass.UNKNOWN or budget is None:
                resource_block = ("resource_snapshot_unavailable", None, resource_class)
                break
            if budget.observed_at_epoch > now_epoch:
                resource_block = ("resource_snapshot_from_future", None, resource_class)
                break
            if now_epoch - budget.observed_at_epoch > policy.snapshot_max_age_seconds:
                resource_block = ("resource_snapshot_stale", budget.reset_at_epoch, resource_class)
                break

            retry_candidates = [
                value for value in (budget.retry_after_epoch, budget.reset_at_epoch)
                if value is not None and value > now_epoch
            ]
            if budget.remaining_units == 0 or (
                budget.retry_after_epoch is not None and budget.retry_after_epoch > now_epoch
            ):
                retry_at = max(retry_candidates) if retry_candidates else None
                resource_block = ("resource_rate_limited", retry_at, resource_class)
                break
            if budget.remaining_units is None:
                resource_block = ("resource_remaining_unknown", budget.reset_at_epoch, resource_class)
                break

            available = (
                budget.remaining_units
                - capacity.active_cost_by_resource.get(resource_class, 0)
                - selected_cost.get(resource_class, 0)
            )
            if available < estimated_cost:
                resource_block = ("resource_capacity", budget.reset_at_epoch, resource_class)
                break
            reserve = policy.resource_reserve_units[resource_class]
            remaining_after_request = available - estimated_cost
            if request.priority_class != PriorityClass.RECOVERY and remaining_after_request < reserve:
                resource_block = ("reserved_resource_headroom", budget.reset_at_epoch, resource_class)
                break

        if resource_block is not None:
            reason, retry_at, blocked_resource = resource_block
            decisions.append(_defer(
                request, reason, effective, retry_at,
                blocked_resource_class=blocked_resource,
            ))
            continue
        decisions.append(AdmissionDecision(
            request_id=request.request_id,
            admitted=True,
            reason="admitted_within_measured_budget",
            resource_class=request.resource_class,
            priority_class=request.priority_class,
            effective_priority=effective,
            resource_costs=request.resource_costs,
        ))
        selected_count += 1
        for resource_class, estimated_cost in request.resource_costs:
            selected_cost[resource_class] = selected_cost.get(resource_class, 0) + estimated_cost
        if request.mutates_target:
            busy_targets.add(request.target_repository)

    return decisions
