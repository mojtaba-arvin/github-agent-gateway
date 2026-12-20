from __future__ import annotations

import unittest

from gateway.admission import (
    AdmissionPolicy,
    CapacityState,
    PriorityClass,
    RequestDemand,
    ResourceBudget,
    ResourceClass,
    effective_priority,
    priority_for_operation,
    resource_class_for_request,
    select_admissions,
)


def make_policy(
    *,
    max_in_flight: int = 4,
    reserved_recovery_slots: int = 1,
    aging_interval_seconds: int = 100,
    snapshot_max_age_seconds: int = 60,
    reserve_core: int = 2,
    reserve_graphql: int = 1,
    reserve_search: int = 1,
    reserve_secondary: int = 0,
    reserve_upload: int = 0,
    reserve_unknown: int = 0,
) -> AdmissionPolicy:
    return AdmissionPolicy(
        max_in_flight=max_in_flight,
        reserved_recovery_slots=reserved_recovery_slots,
        aging_interval_seconds=aging_interval_seconds,
        snapshot_max_age_seconds=snapshot_max_age_seconds,
        resource_reserve_units={
            ResourceClass.REST_CORE: reserve_core,
            ResourceClass.GRAPHQL_POINTS: reserve_graphql,
            ResourceClass.SEARCH: reserve_search,
            ResourceClass.SECONDARY: reserve_secondary,
            ResourceClass.UPLOAD: reserve_upload,
            ResourceClass.UNKNOWN: reserve_unknown,
        },
    )


def make_budget(
    resource: ResourceClass = ResourceClass.REST_CORE,
    remaining: int | None = 100,
    *,
    observed_at: int = 100,
    reset_at: int | None = 500,
    retry_after: int | None = None,
) -> ResourceBudget:
    return ResourceBudget(
        resource_class=resource,
        remaining_units=remaining,
        observed_at_epoch=observed_at,
        reset_at_epoch=reset_at,
        retry_after_epoch=retry_after,
    )


def make_request(
    request_id: str,
    *,
    operation: str = "rest.pull_requests.update_branch",
    target: str | None = None,
    resource: ResourceClass = ResourceClass.REST_CORE,
    priority: PriorityClass | None = None,
    admitted_at: int = 100,
    cost: int = 1,
    mutates: bool = True,
    due_at: int = 0,
    graphql_mutation: bool = False,
    is_apply: bool = False,
    resource_costs=None,
) -> RequestDemand:
    return RequestDemand(
        request_id=request_id,
        operation=operation,
        target_repository=target or f"owner/{request_id}",
        resource_class=resource,
        priority_class=priority if priority is not None else priority_for_operation(operation),
        admitted_at_epoch=admitted_at,
        estimated_cost_units=cost,
        mutates_target=mutates,
        due_at_epoch=due_at,
        graphql_mutation=graphql_mutation,
        is_apply=is_apply,
        resource_costs=resource_costs or (),
    )


def make_capacity(
    budgets: dict[ResourceClass, ResourceBudget] | None = None,
    *,
    active: int = 0,
    active_cost: dict[ResourceClass, int] | None = None,
    busy_targets: frozenset[str] = frozenset(),
    secondary_cooldown_until: int | None = None,
) -> CapacityState:
    return CapacityState(
        budgets=budgets or {
            resource: make_budget(resource)
            for resource in ResourceClass
            if resource != ResourceClass.UNKNOWN
        },
        active_in_flight_total=active,
        active_cost_by_resource=active_cost or {},
        active_mutations_by_target=busy_targets,
        secondary_cooldown_until_epoch=secondary_cooldown_until,
    )


class ResourceClassificationTests(unittest.TestCase):
    def test_resource_buckets_remain_distinct(self):
        self.assertEqual(resource_class_for_request("rest", "core"), ResourceClass.REST_CORE)
        self.assertEqual(resource_class_for_request("graphql", "graphql"), ResourceClass.GRAPHQL_POINTS)
        self.assertEqual(resource_class_for_request("rest", "search"), ResourceClass.SEARCH)
        self.assertEqual(resource_class_for_request("upload", None), ResourceClass.UPLOAD)
        self.assertEqual(
            resource_class_for_request("rest", "core", secondary_rate_limit=True),
            ResourceClass.SECONDARY,
        )
        self.assertEqual(resource_class_for_request("rest", None), ResourceClass.UNKNOWN)

    def test_dual_mode_bootstrap_priority_requires_validated_apply_classification(self):
        request = make_request(
            "bootstrap-apply",
            operation="bootstrap.adoption",
            priority=PriorityClass.APPLY_RELEASE,
            is_apply=True,
        )
        self.assertEqual(request.priority_class, PriorityClass.APPLY_RELEASE)
        with self.assertRaisesRegex(ValueError, "reviewed operation allowlist"):
            make_request(
                "bootstrap-spoof",
                operation="bootstrap.adoption",
                priority=PriorityClass.APPLY_RELEASE,
                is_apply=False,
            )

    def test_graphql_mutation_priority_requires_trusted_parsed_classification(self):
        request = make_request(
            "graphql-mutation",
            operation="graphql.request",
            resource=ResourceClass.GRAPHQL_POINTS,
            priority=PriorityClass.APPLY_RELEASE,
            graphql_mutation=True,
        )
        self.assertEqual(request.priority_class, PriorityClass.APPLY_RELEASE)
        with self.assertRaisesRegex(ValueError, "reviewed operation allowlist"):
            make_request(
                "graphql-spoof",
                operation="graphql.request",
                resource=ResourceClass.GRAPHQL_POINTS,
                priority=PriorityClass.APPLY_RELEASE,
                graphql_mutation=False,
            )

    def test_request_cannot_spoof_a_higher_priority_class(self):
        with self.assertRaisesRegex(ValueError, "reviewed operation allowlist"):
            make_request(
                "spoofed",
                operation="rest.issues.list",
                priority=PriorityClass.RECOVERY,
            )

    def test_priority_is_derived_from_reviewed_operation_allowlist(self):
        self.assertEqual(priority_for_operation("workflow.run.cancel"), PriorityClass.RECOVERY)
        self.assertEqual(priority_for_operation("rest.pull_requests.update_branch"), PriorityClass.APPLY_RELEASE)
        self.assertEqual(priority_for_operation("bootstrap.self_adoption.apply"), PriorityClass.APPLY_RELEASE)
        self.assertEqual(priority_for_operation("rest.issues.list"), PriorityClass.BACKGROUND)
        self.assertEqual(priority_for_operation("rest.refs.delete"), PriorityClass.APPLY_RELEASE)
        self.assertEqual(priority_for_operation("graphql.request", graphql_mutation=True), PriorityClass.APPLY_RELEASE)
        self.assertEqual(priority_for_operation("bootstrap.adoption", is_apply=True), PriorityClass.APPLY_RELEASE)
        self.assertEqual(priority_for_operation("bootstrap.adoption"), PriorityClass.BACKGROUND)
        self.assertEqual(priority_for_operation("unknown.user.supplied.priority"), PriorityClass.BACKGROUND)


class AdmissionPolicyTests(unittest.TestCase):
    def test_global_in_flight_limit_bounds_selected_work(self):
        policy = make_policy(max_in_flight=2, reserved_recovery_slots=0)
        requests = [make_request("a"), make_request("b"), make_request("c")]
        decisions = select_admissions(requests, policy, make_capacity(active=1), now_epoch=100)
        self.assertEqual(sum(item.admitted for item in decisions), 1)
        self.assertEqual([item.reason for item in decisions].count("global_in_flight_capacity"), 2)

    def test_same_target_mutations_remain_serialized_but_other_targets_progress(self):
        policy = make_policy(max_in_flight=3, reserved_recovery_slots=0)
        requests = [
            make_request("same", target="owner/shared"),
            make_request("other", target="owner/independent"),
        ]
        capacity = make_capacity(busy_targets=frozenset({"owner/shared"}))
        decisions = select_admissions(requests, policy, capacity, now_epoch=100)
        by_id = {item.request_id: item for item in decisions}
        self.assertFalse(by_id["same"].admitted)
        self.assertEqual(by_id["same"].reason, "target_mutation_already_in_flight")
        self.assertTrue(by_id["other"].admitted)

    def test_resource_exhaustion_defers_only_matching_bucket(self):
        policy = make_policy(max_in_flight=3, reserved_recovery_slots=0)
        budgets = {
            ResourceClass.REST_CORE: make_budget(ResourceClass.REST_CORE, 20),
            ResourceClass.GRAPHQL_POINTS: make_budget(ResourceClass.GRAPHQL_POINTS, 0, reset_at=250),
        }
        requests = [
            make_request("core", resource=ResourceClass.REST_CORE),
            make_request("graphql", resource=ResourceClass.GRAPHQL_POINTS),
        ]
        decisions = select_admissions(requests, policy, make_capacity(budgets), now_epoch=100)
        by_id = {item.request_id: item for item in decisions}
        self.assertTrue(by_id["core"].admitted)
        self.assertFalse(by_id["graphql"].admitted)
        self.assertEqual(by_id["graphql"].reason, "resource_rate_limited")
        self.assertEqual(by_id["graphql"].retry_at_epoch, 250)

    def test_multi_resource_request_requires_capacity_in_every_bucket(self):
        policy = make_policy(
            max_in_flight=3, reserved_recovery_slots=0,
            reserve_core=0, reserve_graphql=0,
        )
        request = make_request(
            "multi",
            resource=ResourceClass.REST_CORE,
            cost=5,
            resource_costs={
                ResourceClass.REST_CORE: 5,
                ResourceClass.GRAPHQL_POINTS: 3,
            },
        )
        capacity = make_capacity({
            ResourceClass.REST_CORE: make_budget(ResourceClass.REST_CORE, 20),
            ResourceClass.GRAPHQL_POINTS: make_budget(ResourceClass.GRAPHQL_POINTS, 2),
        })
        decision = select_admissions([request], policy, capacity, now_epoch=100)[0]
        self.assertFalse(decision.admitted)
        self.assertEqual(decision.reason, "resource_capacity")
        self.assertEqual(decision.blocked_resource_class, ResourceClass.GRAPHQL_POINTS)
        self.assertEqual(
            decision.resource_costs,
            (
                (ResourceClass.GRAPHQL_POINTS, 3),
                (ResourceClass.REST_CORE, 5),
            ),
        )

    def test_selected_multi_resource_costs_are_charged_to_every_bucket(self):
        policy = make_policy(
            max_in_flight=3, reserved_recovery_slots=0,
            reserve_core=0, reserve_graphql=0,
        )
        requests = [
            make_request(
                "first", resource=ResourceClass.REST_CORE, cost=8,
                resource_costs={
                    ResourceClass.REST_CORE: 8,
                    ResourceClass.GRAPHQL_POINTS: 8,
                },
            ),
            make_request(
                "second", resource=ResourceClass.GRAPHQL_POINTS, cost=5,
            ),
        ]
        capacity = make_capacity({
            ResourceClass.REST_CORE: make_budget(ResourceClass.REST_CORE, 20),
            ResourceClass.GRAPHQL_POINTS: make_budget(ResourceClass.GRAPHQL_POINTS, 10),
        })
        decisions = select_admissions(requests, policy, capacity, now_epoch=100)
        by_id = {item.request_id: item for item in decisions}
        self.assertTrue(by_id["first"].admitted)
        self.assertFalse(by_id["second"].admitted)
        self.assertEqual(by_id["second"].reason, "resource_capacity")
        self.assertEqual(by_id["second"].blocked_resource_class, ResourceClass.GRAPHQL_POINTS)

    def test_secondary_cooldown_defers_all_resource_buckets(self):
        policy = make_policy(max_in_flight=3, reserved_recovery_slots=0)
        requests = [
            make_request("core", resource=ResourceClass.REST_CORE),
            make_request("graphql", resource=ResourceClass.GRAPHQL_POINTS),
            make_request("recovery", operation="workflow.run.cancel", resource=ResourceClass.REST_CORE),
        ]
        capacity = make_capacity(secondary_cooldown_until=220)
        decisions = select_admissions(requests, policy, capacity, now_epoch=100)
        self.assertEqual(len(decisions), 3)
        self.assertTrue(all(not item.admitted for item in decisions))
        self.assertTrue(all(item.reason == "secondary_rate_limit_cooldown" for item in decisions))
        self.assertTrue(all(item.retry_at_epoch == 220 for item in decisions))

    def test_secondary_limit_is_a_global_cooldown_not_a_request_bucket(self):
        with self.assertRaisesRegex(ValueError, "global cooldown overlay"):
            make_request("secondary", resource=ResourceClass.SECONDARY)
        policy = make_policy(max_in_flight=2, reserved_recovery_slots=0)
        decision = select_admissions(
            [make_request("core", resource=ResourceClass.REST_CORE)],
            policy,
            make_capacity(secondary_cooldown_until=220),
            now_epoch=100,
        )[0]
        self.assertFalse(decision.admitted)
        self.assertEqual(decision.reason, "secondary_rate_limit_cooldown")
        self.assertEqual(decision.retry_at_epoch, 220)

    def test_normal_work_preserves_measured_resource_headroom_for_recovery(self):
        policy = make_policy(reserve_core=3, reserved_recovery_slots=0)
        normal = make_request("normal", cost=8, priority=PriorityClass.APPLY_RELEASE)
        recovery = make_request("recovery", operation="workflow.run.cancel", cost=8)
        capacity = make_capacity({
            ResourceClass.REST_CORE: make_budget(ResourceClass.REST_CORE, 10),
        })
        decisions = select_admissions([normal], policy, capacity, now_epoch=100)
        self.assertFalse(decisions[0].admitted)
        self.assertEqual(decisions[0].reason, "reserved_resource_headroom")
        recovery_decision = select_admissions([recovery], policy, capacity, now_epoch=100)[0]
        self.assertTrue(recovery_decision.admitted)

    def test_recovery_work_keeps_its_reserved_global_slot_under_saturation(self):
        policy = make_policy(
            max_in_flight=4, reserved_recovery_slots=1, aging_interval_seconds=100,
            snapshot_max_age_seconds=200,
        )
        requests = [
            make_request(
                "aged-background", operation="rest.issues.list",
                priority=PriorityClass.BACKGROUND, admitted_at=0, mutates=False,
            ),
            make_request(
                "recovery", operation="workflow.run.cancel",
                admitted_at=100, mutates=False,
            ),
        ]
        decisions = select_admissions(requests, policy, make_capacity(active=3), now_epoch=200)
        by_id = {item.request_id: item for item in decisions}
        self.assertFalse(by_id["aged-background"].admitted)
        self.assertEqual(by_id["aged-background"].reason, "reserved_recovery_capacity")
        self.assertTrue(by_id["recovery"].admitted)

    def test_resource_snapshot_staleness_fails_closed(self):
        policy = make_policy(snapshot_max_age_seconds=10)
        capacity = make_capacity({
            ResourceClass.REST_CORE: make_budget(ResourceClass.REST_CORE, 50, observed_at=1),
        })
        decision = select_admissions([make_request("stale")], policy, capacity, now_epoch=100)[0]
        self.assertFalse(decision.admitted)
        self.assertEqual(decision.reason, "resource_snapshot_stale")

    def test_future_dated_resource_snapshot_fails_closed(self):
        policy = make_policy()
        capacity = make_capacity({
            ResourceClass.REST_CORE: make_budget(ResourceClass.REST_CORE, 50, observed_at=150),
        })
        decision = select_admissions([make_request("future")], policy, capacity, now_epoch=100)[0]
        self.assertFalse(decision.admitted)
        self.assertEqual(decision.reason, "resource_snapshot_from_future")

    def test_missing_or_unknown_resource_snapshot_fails_closed(self):
        policy = make_policy()
        decision = select_admissions(
            [make_request("unknown", resource=ResourceClass.UNKNOWN)],
            policy,
            make_capacity(),
            now_epoch=100,
        )[0]
        self.assertFalse(decision.admitted)
        self.assertEqual(decision.reason, "resource_snapshot_unavailable")

    def test_not_due_work_is_deferred_to_its_durable_due_time(self):
        policy = make_policy()
        decision = select_admissions(
            [make_request("later", due_at=250)],
            policy,
            make_capacity(),
            now_epoch=100,
        )[0]
        self.assertFalse(decision.admitted)
        self.assertEqual(decision.reason, "not_due")
        self.assertEqual(decision.retry_at_epoch, 250)

    def test_fairness_aging_promotes_old_background_work(self):
        policy = make_policy(aging_interval_seconds=100, max_in_flight=2, reserved_recovery_slots=0)
        old_background = make_request(
            "old", operation="rest.issues.list", priority=PriorityClass.BACKGROUND, admitted_at=0,
        )
        new_apply = make_request(
            "new", operation="rest.pull_requests.update_branch", priority=PriorityClass.APPLY_RELEASE,
            admitted_at=190,
        )
        decisions = select_admissions([new_apply, old_background], policy, make_capacity(), now_epoch=200)
        self.assertEqual([item.request_id for item in decisions], ["old", "new"])
        self.assertEqual(decisions[0].effective_priority, int(PriorityClass.RECOVERY))

    def test_equal_priority_uses_oldest_admission_first(self):
        policy = make_policy(max_in_flight=2, reserved_recovery_slots=0)
        newer = make_request("newer", operation="rest.issues.list", admitted_at=90, mutates=False)
        older = make_request("older", operation="rest.issues.list", admitted_at=10, mutates=False)
        decisions = select_admissions([newer, older], policy, make_capacity(), now_epoch=100)
        self.assertEqual([item.request_id for item in decisions], ["older", "newer"])

    def test_duplicate_request_ids_are_rejected(self):
        policy = make_policy()
        requests = [make_request("duplicate"), make_request("duplicate", target="owner/other")]
        with self.assertRaisesRegex(ValueError, "unique"):
            select_admissions(requests, policy, make_capacity(), now_epoch=100)

    def test_policy_requires_explicit_complete_numeric_configuration(self):
        with self.assertRaisesRegex(ValueError, "cover every resource class"):
            AdmissionPolicy(
                max_in_flight=4,
                reserved_recovery_slots=1,
                aging_interval_seconds=100,
                snapshot_max_age_seconds=60,
                resource_reserve_units={ResourceClass.REST_CORE: 2},
            )


if __name__ == "__main__":
    unittest.main()
