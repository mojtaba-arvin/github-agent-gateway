from __future__ import annotations

import unittest

from gateway.admission import (
    AdmissionPolicy,
    CapacityState,
    PriorityClass,
    RequestDemand,
    ResourceBudget,
    ResourceClass,
    priority_for_operation,
    select_admissions,
)


def policy(max_in_flight: int = 5) -> AdmissionPolicy:
    return AdmissionPolicy(
        max_in_flight=max_in_flight,
        reserved_recovery_slots=0,
        aging_interval_seconds=60,
        snapshot_max_age_seconds=60,
        resource_reserve_units={
            ResourceClass.REST_CORE: 0,
            ResourceClass.GRAPHQL_POINTS: 0,
            ResourceClass.SEARCH: 0,
            ResourceClass.SECONDARY: 0,
            ResourceClass.UPLOAD: 0,
            ResourceClass.UNKNOWN: 0,
        },
    )


def capacity(
    *,
    active: int = 0,
    busy: frozenset[str] = frozenset(),
    observed_at_epoch: int = 1_000,
) -> CapacityState:
    budgets = {
        resource: ResourceBudget(
            resource_class=resource,
            remaining_units=10_000,
            observed_at_epoch=observed_at_epoch,
            reset_at_epoch=observed_at_epoch + 1_000,
        )
        for resource in (
            ResourceClass.REST_CORE,
            ResourceClass.GRAPHQL_POINTS,
            ResourceClass.SEARCH,
            ResourceClass.UPLOAD,
        )
    }
    return CapacityState(
        budgets=budgets,
        active_in_flight_total=active,
        active_cost_by_resource={},
        active_mutations_by_target=busy,
    )


def request(number: int, target: str) -> RequestDemand:
    operation = "rest.pull_requests.update_branch"
    return RequestDemand(
        request_id=f"request-{number:03d}",
        operation=operation,
        target_repository=target,
        resource_class=ResourceClass.REST_CORE,
        priority_class=priority_for_operation(operation),
        admitted_at_epoch=1_000,
        estimated_cost_units=1,
        mutates_target=True,
        due_at_epoch=1_000,
    )


class GatewayCapacityScenarioTests(unittest.TestCase):
    def test_one_hundred_distinct_targets_are_admitted_in_twenty_bounded_scans(self):
        """Policy-level acceptance: five per scan, asynchronous completion between scans.

        This deliberately does not claim that production GitHub Actions can sustain
        100/minute. It proves the selector has no hidden global five-request ceiling
        across independent durable scans when measured capacity permits five active
        operations per scan.
        """
        pending = [request(i, f"owner/target-{i:03d}") for i in range(100)]
        admitted: list[str] = []

        for scan_number in range(20):
            decisions = select_admissions(
                pending,
                policy(max_in_flight=5),
                capacity(),
                now_epoch=1_000 + scan_number,
            )
            selected = {item.request_id for item in decisions if item.admitted}
            self.assertEqual(len(selected), 5, f"scan {scan_number + 1} should admit five")
            admitted.extend(sorted(selected))
            pending = [item for item in pending if item.request_id not in selected]

        self.assertEqual(len(admitted), 100)
        self.assertEqual(len(set(admitted)), 100)
        self.assertEqual(pending, [])

    def test_repeated_target_mutations_remain_one_at_a_time(self):
        pending = [request(i, "owner/shared-target") for i in range(100)]
        admitted: list[str] = []

        for scan_number in range(100):
            decisions = select_admissions(
                pending,
                policy(max_in_flight=5),
                capacity(observed_at_epoch=1_000 + scan_number),
                now_epoch=1_000 + scan_number,
            )
            selected = [item.request_id for item in decisions if item.admitted]
            self.assertEqual(len(selected), 1)
            admitted.extend(selected)
            pending = [item for item in pending if item.request_id not in set(selected)]

        self.assertEqual(len(admitted), 100)
        self.assertEqual(pending, [])

    def test_active_global_capacity_is_not_exceeded(self):
        requests = [request(i, f"owner/target-{i:03d}") for i in range(100)]
        decisions = select_admissions(
            requests,
            policy(max_in_flight=5),
            capacity(active=3),
            now_epoch=1_000,
        )
        self.assertEqual(sum(item.admitted for item in decisions), 2)
        self.assertEqual(
            sum(item.reason == "global_in_flight_capacity" for item in decisions),
            98,
        )

    def test_target_lock_blocks_only_the_matching_target(self):
        requests = [
            request(1, "owner/busy"),
            request(2, "owner/free-a"),
            request(3, "owner/free-b"),
        ]
        decisions = select_admissions(
            requests,
            policy(max_in_flight=5),
            capacity(busy=frozenset({"owner/busy"})),
            now_epoch=1_000,
        )
        by_id = {item.request_id: item for item in decisions}
        self.assertFalse(by_id["request-001"].admitted)
        self.assertEqual(by_id["request-001"].reason, "target_mutation_already_in_flight")
        self.assertTrue(by_id["request-002"].admitted)
        self.assertTrue(by_id["request-003"].admitted)


    def test_full_global_capacity_defers_all_pending_requests(self):
        requests = [request(i, f"owner/target-{i:03d}") for i in range(100)]
        decisions = select_admissions(
            requests,
            policy(max_in_flight=5),
            capacity(active=5),
            now_epoch=1_000,
        )
        self.assertEqual(sum(item.admitted for item in decisions), 0)
        self.assertEqual(len(decisions), 100)
        self.assertTrue(
            all(item.reason == "global_in_flight_capacity" for item in decisions)
        )


if __name__ == "__main__":
    unittest.main()


class TimedIngressAcceptanceTests(unittest.TestCase):
    """Deterministic, no-network 100/minute queue-selector acceptance model."""

    def simulate(self, *, target_count: int, service_seconds: int = 2) -> dict:
        base = 2_000
        # 100 unique durable requests arrive evenly across a 60-second ingress window.
        requests = [
            RequestDemand(
                request_id=f"ingress-{index:03d}",
                operation="rest.pull_requests.update_branch",
                target_repository=f"owner/target-{index % target_count:03d}",
                resource_class=ResourceClass.REST_CORE,
                priority_class=priority_for_operation("rest.pull_requests.update_branch"),
                admitted_at_epoch=base + (index * 60) // 100,
                estimated_cost_units=1,
                mutates_target=True,
                due_at_epoch=base + (index * 60) // 100,
            )
            for index in range(100)
        ]
        # Durable admission is independent of Apply dispatch: all 100 markers exist
        # before the simulated worker starts selecting due work.
        durable_ids = {item.request_id for item in requests}
        admitted_ids: set[str] = set()
        completed_ids: set[str] = set()
        active: dict[str, tuple[int, str]] = {}
        max_global_active = 0
        max_target_active = 0
        completed_at_window_end = 0
        end = base + 600

        for now in range(base, end + 1):
            for request_id, (finish_at, _target) in list(active.items()):
                if finish_at <= now:
                    completed_ids.add(request_id)
                    del active[request_id]

            if now == base + 60:
                completed_at_window_end = len(completed_ids)

            pending = [
                item for item in requests
                if item.request_id not in admitted_ids and item.due_at_epoch <= now
            ]
            active_targets = [target for _finish, target in active.values()]
            budgets = {
                resource: ResourceBudget(
                    resource_class=resource,
                    remaining_units=10_000,
                    observed_at_epoch=now,
                    reset_at_epoch=now + 3_600,
                )
                for resource in (
                    ResourceClass.REST_CORE,
                    ResourceClass.GRAPHQL_POINTS,
                    ResourceClass.SEARCH,
                    ResourceClass.UPLOAD,
                )
            }
            decisions = select_admissions(
                pending,
                policy(max_in_flight=5),
                CapacityState(
                    budgets=budgets,
                    active_in_flight_total=len(active),
                    active_cost_by_resource={ResourceClass.REST_CORE: len(active)},
                    active_mutations_by_target=frozenset(active_targets),
                ),
                now_epoch=now,
            )
            for decision in decisions:
                if not decision.admitted:
                    continue
                request = next(item for item in pending if item.request_id == decision.request_id)
                admitted_ids.add(decision.request_id)
                active[decision.request_id] = (
                    now + service_seconds,
                    request.target_repository,
                )

            max_global_active = max(max_global_active, len(active))
            target_counts: dict[str, int] = {}
            for _finish, target in active.values():
                target_counts[target] = target_counts.get(target, 0) + 1
            max_target_active = max(max_target_active, max(target_counts.values(), default=0))

            if len(completed_ids) == 100:
                return {
                    "durable": len(durable_ids),
                    "admitted": len(admitted_ids),
                    "completed": len(completed_ids),
                    "completed_by_60s": completed_at_window_end,
                    "max_global_active": max_global_active,
                    "max_target_active": max_target_active,
                    "completion_elapsed_seconds": now - base,
                }

        self.fail("simulated queue did not drain within the bounded 10-minute horizon")

    def test_100_distinct_targets_accept_and_drain_at_100_per_minute(self):
        result = self.simulate(target_count=100, service_seconds=2)
        self.assertEqual(result["durable"], 100)
        self.assertEqual(result["admitted"], 100)
        self.assertEqual(result["completed"], 100)
        self.assertGreaterEqual(result["completed_by_60s"], 95)
        self.assertLessEqual(result["max_global_active"], 5)
        self.assertEqual(result["max_target_active"], 1)
        self.assertLessEqual(result["completion_elapsed_seconds"], 62)

    def test_repeated_target_portfolio_preserves_all_work_and_serializes_mutations(self):
        result = self.simulate(target_count=2, service_seconds=2)
        self.assertEqual(result["durable"], 100)
        self.assertEqual(result["admitted"], 100)
        self.assertEqual(result["completed"], 100)
        self.assertLess(result["completed_by_60s"], 100)
        self.assertLessEqual(result["max_global_active"], 5)
        self.assertEqual(result["max_target_active"], 1)
        self.assertGreater(result["completion_elapsed_seconds"], 60)
