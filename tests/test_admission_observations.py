from __future__ import annotations

import unittest

from gateway.admission_observations import (
    aggregate_usage_snapshots,
    build_shadow_decisions,
    policy_from_mapping,
)


OPERATION = "rest.pull_requests.update_branch"
TARGET_ID = "sha256:" + "a" * 64


def usage_snapshot(
    cost: int = 1,
    *,
    operation: str = OPERATION,
    generated_at: int = 99,
    observed_at: int = 99,
    remaining: int | None = 20,
    credential_kind: str = "installation",
    resource_class: str = "rest_core",
    operation_variant: str | None = None,
    secondary: bool = False,
    retry_after: int | None = None,
) -> dict:
    group = {
        "credential_kind": credential_kind,
        "resource_class": resource_class,
        "observed_cost_units": cost,
        "cost_units_known_count": 1,
        "count": 1,
    }
    rate_limit = {
        "credential_kind": credential_kind,
        "resource_class": "secondary" if secondary else resource_class,
        "observed_at_epoch": observed_at,
        "remaining_units": None if secondary else remaining,
        "reset_at_epoch": None if secondary else 500,
        "retry_after_epoch": retry_after,
    }
    return {
        "schema_version": 4,
        "generated_at_epoch": generated_at,
        "operation": operation,
        "operation_variant": operation_variant or ("mutation" if operation == "graphql.request" else "default"),
        "capability_id": "GH-020",
        "groups": [group],
        "rate_limits": [rate_limit],
    }


def usage_snapshot_multi(
    core_cost: int = 1,
    graphql_cost: int = 2,
    *,
    generated_at: int = 99,
    observed_at: int = 99,
    graphql_cost_known: bool = True,
) -> dict:
    snapshot = usage_snapshot(generated_at=generated_at, observed_at=observed_at)
    snapshot["groups"] = [
        {
            "credential_kind": "installation",
            "resource_class": "rest_core",
            "observed_cost_units": core_cost,
            "cost_units_known_count": 1,
            "count": 1,
        },
        {
            "credential_kind": "installation",
            "resource_class": "graphql_points",
            "observed_cost_units": graphql_cost if graphql_cost_known else 0,
            "cost_units_known_count": 1 if graphql_cost_known else 0,
            "count": 1,
        },
    ]
    snapshot["rate_limits"] = [
        {
            "credential_kind": "installation",
            "resource_class": "rest_core",
            "observed_at_epoch": observed_at,
            "remaining_units": 20,
            "reset_at_epoch": 500,
            "retry_after_epoch": None,
        },
        {
            "credential_kind": "installation",
            "resource_class": "graphql_points",
            "observed_at_epoch": observed_at,
            "remaining_units": 20,
            "reset_at_epoch": 500,
            "retry_after_epoch": None,
        },
    ]
    return snapshot


def policy_config() -> dict:
    return {
        "max_in_flight": 3,
        "reserved_recovery_slots": 1,
        "aging_interval_seconds": 100,
        "snapshot_max_age_seconds": 100,
        "resource_reserve_units": {
            "rest_core": 0,
            "graphql_points": 0,
            "search": 0,
            "secondary": 0,
            "upload": 0,
            "unknown": 0,
        },
    }


def candidate(
    request_id: str = "req-1",
    *,
    operation: str = OPERATION,
    resource_class: str = "rest_core",
    target_id: str = TARGET_ID,
    mutates_target: bool = True,
    **extra,
) -> dict:
    return {
        "request_id": request_id,
        "operation": operation,
        "operation_variant": extra.pop(
            "operation_variant", "mutation" if operation == "graphql.request" else "default"
        ),
        "resource_class": resource_class,
        "target_id": target_id,
        "admitted_at_epoch": 90,
        "due_at_epoch": 0,
        "mutates_target": mutates_target,
        **extra,
    }


class UsageAggregationTests(unittest.TestCase):
    def test_operation_costs_use_nearest_rank_p50_and_p95(self):
        snapshots = [
            usage_snapshot(cost, generated_at=95 + index, observed_at=95 + index)
            for index, cost in enumerate((1, 2, 3, 4, 10))
        ]
        result = aggregate_usage_snapshots(
            snapshots,
            now_epoch=100,
            snapshot_max_age_seconds=20,
            cost_sample_max_age_seconds=50,
        )
        cost = result["operation_costs"][0]
        self.assertEqual(cost["sample_count"], 5)
        self.assertEqual(cost["p50_cost_units"], 3)
        self.assertEqual(cost["p95_cost_units"], 10)
        self.assertEqual(cost["sample_status"], "ready")
        self.assertEqual(result["resource_budgets"][0]["remaining_units"], 20)

    def test_operation_costs_preserve_every_resource_bucket(self):
        snapshots = [
            usage_snapshot_multi(core_cost, graphql_cost, generated_at=95 + index, observed_at=95 + index)
            for index, (core_cost, graphql_cost) in enumerate(((1, 2), (2, 3), (3, 4), (4, 5), (10, 12)))
        ]
        result = aggregate_usage_snapshots(
            snapshots,
            now_epoch=100,
            snapshot_max_age_seconds=20,
            cost_sample_max_age_seconds=50,
        )
        costs = {item["resource_class"]: item for item in result["operation_costs"]}
        self.assertEqual(set(costs), {"rest_core", "graphql_points"})
        self.assertEqual(costs["rest_core"]["p95_cost_units"], 10)
        self.assertEqual(costs["graphql_points"]["p95_cost_units"], 12)
        self.assertEqual({item["resource_class"] for item in result["resource_budgets"]},
                         {"rest_core", "graphql_points"})

    def test_missing_cost_for_one_bucket_makes_whole_operation_insufficient(self):
        snapshots = [
            usage_snapshot_multi(
                core_cost=cost, graphql_cost=0, graphql_cost_known=False,
            )
            for cost in (1, 2, 3, 4, 10)
        ]
        result = aggregate_usage_snapshots(
            snapshots,
            now_epoch=100,
            snapshot_max_age_seconds=30,
            cost_sample_max_age_seconds=50,
        )
        costs = {item["resource_class"]: item for item in result["operation_costs"]}
        self.assertEqual(costs["rest_core"]["sample_status"], "ready")
        self.assertEqual(costs["graphql_points"]["sample_count"], 0)
        self.assertEqual(costs["graphql_points"]["sample_status"], "insufficient_samples")

    def test_non_installation_rate_limit_snapshots_do_not_set_capacity(self):
        snapshot = usage_snapshot()
        snapshot["rate_limits"][0]["credential_kind"] = "job_token"
        result = aggregate_usage_snapshots(
            [snapshot],
            now_epoch=100,
            snapshot_max_age_seconds=30,
            cost_sample_max_age_seconds=50,
        )
        self.assertEqual(result["resource_budgets"], [])
        self.assertEqual(result["non_installation_rate_limit_snapshots_skipped"], 1)

    def test_non_installation_usage_does_not_contribute_to_installation_cost(self):
        snapshots = [
            usage_snapshot(100, credential_kind="job_token"),
            usage_snapshot(2, credential_kind="installation"),
        ]
        result = aggregate_usage_snapshots(
            snapshots,
            now_epoch=100,
            snapshot_max_age_seconds=20,
            cost_sample_max_age_seconds=50,
        )
        cost = result["operation_costs"][0]
        self.assertEqual(cost["sample_count"], 1)
        self.assertEqual(cost["observed_cost_units_total"], 2)
        self.assertEqual(cost["sample_status"], "insufficient_samples")
        self.assertEqual(result["non_installation_groups_skipped"], 1)

    def test_stale_cost_artifact_is_excluded_but_fresh_rate_snapshot_is_retained(self):
        result = aggregate_usage_snapshots(
            [usage_snapshot(9, generated_at=1, observed_at=95)],
            now_epoch=100,
            snapshot_max_age_seconds=10,
            cost_sample_max_age_seconds=50,
        )
        self.assertEqual(result["stale_cost_artifacts"], 1)
        self.assertEqual(result["operation_costs"][0]["sample_count"], 0)
        self.assertIsNone(result["operation_costs"][0]["p95_cost_units"])
        self.assertEqual(len(result["resource_budgets"]), 1)

    def test_future_cost_artifact_is_excluded(self):
        result = aggregate_usage_snapshots(
            [usage_snapshot(9, generated_at=101, observed_at=99)],
            now_epoch=100,
            snapshot_max_age_seconds=10,
            cost_sample_max_age_seconds=50,
        )
        self.assertEqual(result["future_cost_artifacts"], 1)
        self.assertEqual(result["operation_costs"][0]["sample_count"], 0)
        self.assertIsNone(result["operation_costs"][0]["p95_cost_units"])

    def test_stale_and_future_rate_limit_snapshots_are_not_used(self):
        result = aggregate_usage_snapshots(
            [
                usage_snapshot(1, generated_at=99, observed_at=1),
                usage_snapshot(1, generated_at=99, observed_at=101),
            ],
            now_epoch=100,
            snapshot_max_age_seconds=10,
            cost_sample_max_age_seconds=50,
        )
        self.assertEqual(result["stale_rate_limit_snapshots"], 1)
        self.assertEqual(result["future_rate_limit_snapshots"], 1)
        self.assertEqual(result["resource_budgets"], [])

    def test_latest_secondary_event_controls_global_cooldown(self):
        snapshots = [
            usage_snapshot(1, generated_at=90, observed_at=80, secondary=True, retry_after=200),
            usage_snapshot(1, generated_at=95, observed_at=90, secondary=True, retry_after=150),
        ]
        result = aggregate_usage_snapshots(
            snapshots,
            now_epoch=100,
            snapshot_max_age_seconds=30,
            cost_sample_max_age_seconds=50,
        )
        self.assertEqual(result["secondary_cooldown_until_epoch"], 150)

    def test_expired_latest_secondary_event_clears_older_cooldown(self):
        snapshots = [
            usage_snapshot(1, generated_at=90, observed_at=80, secondary=True, retry_after=200),
            usage_snapshot(1, generated_at=99, observed_at=99, secondary=True, retry_after=95),
        ]
        result = aggregate_usage_snapshots(
            snapshots,
            now_epoch=100,
            snapshot_max_age_seconds=30,
            cost_sample_max_age_seconds=50,
        )
        self.assertIsNone(result["secondary_cooldown_until_epoch"])

    def test_invalid_artifacts_are_counted_and_ignored(self):
        result = aggregate_usage_snapshots(
            [None, {"schema_version": 3}, usage_snapshot()],
            now_epoch=100,
            snapshot_max_age_seconds=30,
            cost_sample_max_age_seconds=50,
        )
        self.assertEqual(result["artifacts_considered"], 3)
        self.assertEqual(result["artifacts_valid"], 1)
        self.assertEqual(result["artifacts_invalid"], 2)

    def test_artifact_count_is_bounded(self):
        with self.assertRaisesRegex(ValueError, "configured bound"):
            aggregate_usage_snapshots(
                [usage_snapshot(), usage_snapshot()],
                now_epoch=100,
                snapshot_max_age_seconds=30,
                cost_sample_max_age_seconds=50,
                max_snapshots=1,
            )

    def test_no_owner_repository_or_target_values_are_emitted(self):
        result = aggregate_usage_snapshots(
            [usage_snapshot()],
            now_epoch=100,
            snapshot_max_age_seconds=30,
            cost_sample_max_age_seconds=50,
        )
        rendered = str(result)
        self.assertNotIn("owner/repo", rendered)
        self.assertNotIn(TARGET_ID, rendered)


class ShadowDecisionTests(unittest.TestCase):
    def aggregate_with_ready_cost(self) -> dict:
        return aggregate_usage_snapshots(
            [usage_snapshot(cost, generated_at=99, observed_at=99) for cost in (1, 2, 3, 4, 10)],
            now_epoch=100,
            snapshot_max_age_seconds=30,
            cost_sample_max_age_seconds=50,
        )

    def candidate_snapshot(self, requests: list[dict], *, active_requests: list[dict] | None = None) -> dict:
        snapshot = {"schema_version": 1, "observed_at_epoch": 100, "requests": requests}
        if active_requests is None:
            snapshot.update({
                "active_in_flight_total": 0,
                "active_cost_by_resource": {},
                "active_mutations_by_target": [],
            })
        else:
            snapshot["active_requests"] = active_requests
        return snapshot

    def test_shadow_decisions_use_p95_cost_without_mutating_queue(self):
        aggregate = self.aggregate_with_ready_cost()
        policy = policy_from_mapping(policy_config())
        decisions = build_shadow_decisions(
            aggregate,
            self.candidate_snapshot([candidate()]),
            policy,
            now_epoch=100,
        )
        self.assertEqual(decisions[0]["status"], "admitted")
        self.assertEqual(decisions[0]["reason"], "admitted_within_measured_budget")
        self.assertEqual(decisions[0]["effective_priority"], 1)

    def test_shadow_decisions_account_for_all_resource_buckets(self):
        snapshots = [
            usage_snapshot_multi(core_cost, graphql_cost)
            for core_cost, graphql_cost in ((1, 2), (2, 3), (3, 4), (4, 5), (10, 12))
        ]
        aggregate = aggregate_usage_snapshots(
            snapshots,
            now_epoch=100,
            snapshot_max_age_seconds=30,
            cost_sample_max_age_seconds=50,
        )
        policy = policy_from_mapping(policy_config())
        decisions = build_shadow_decisions(
            aggregate,
            self.candidate_snapshot([candidate()]),
            policy,
            now_epoch=100,
        )
        self.assertEqual(decisions[0]["status"], "admitted")
        self.assertEqual(
            decisions[0]["resource_costs"],
            [
                {"resource_class": "graphql_points", "cost_units": 12},
                {"resource_class": "rest_core", "cost_units": 10},
            ],
        )

        graphql_budget = next(
            item for item in aggregate["resource_budgets"]
            if item["resource_class"] == "graphql_points"
        )
        graphql_budget["remaining_units"] = 5
        blocked = build_shadow_decisions(
            aggregate,
            self.candidate_snapshot([candidate()]),
            policy,
            now_epoch=100,
        )
        self.assertEqual(blocked[0]["status"], "deferred")
        self.assertEqual(blocked[0]["reason"], "resource_capacity")
        self.assertEqual(blocked[0]["blocked_resource_class"], "graphql_points")

    def test_active_shadow_load_is_charged_to_every_resource_bucket(self):
        aggregate = aggregate_usage_snapshots(
            [
                usage_snapshot_multi(core_cost, graphql_cost)
                for core_cost, graphql_cost in ((1, 2), (2, 3), (3, 4), (4, 5), (10, 12))
            ],
            now_epoch=100,
            snapshot_max_age_seconds=30,
            cost_sample_max_age_seconds=50,
        )
        active = candidate(
            "active-1",
            target_id="sha256:" + "b" * 64,
            mutates_target=False,
        )
        current = candidate(
            "req-1",
            target_id="sha256:" + "c" * 64,
            mutates_target=False,
        )
        decisions = build_shadow_decisions(
            aggregate,
            self.candidate_snapshot([current], active_requests=[active]),
            policy_from_mapping(policy_config()),
            now_epoch=100,
        )
        self.assertEqual(decisions[0]["status"], "deferred")
        self.assertEqual(decisions[0]["reason"], "resource_capacity")
        self.assertEqual(decisions[0]["blocked_resource_class"], "graphql_points")

    def test_shadow_requires_cost_samples_for_every_resource_bucket(self):
        snapshots = [
            usage_snapshot_multi(
                core_cost=cost, graphql_cost=0, graphql_cost_known=False,
            )
            for cost in (1, 2, 3, 4, 10)
        ]
        aggregate = aggregate_usage_snapshots(
            snapshots,
            now_epoch=100,
            snapshot_max_age_seconds=30,
            cost_sample_max_age_seconds=50,
        )
        decisions = build_shadow_decisions(
            aggregate,
            self.candidate_snapshot([candidate()]),
            policy_from_mapping(policy_config()),
            now_epoch=100,
        )
        self.assertEqual(decisions[0]["status"], "not_evaluated")
        self.assertEqual(decisions[0]["reason"], "insufficient_cost_samples")

    def test_shadow_marks_stale_or_future_candidate_snapshot_not_evaluated(self):
        aggregate = self.aggregate_with_ready_cost()
        policy = policy_from_mapping({**policy_config(), "snapshot_max_age_seconds": 50})
        stale = self.candidate_snapshot([candidate()])
        stale["observed_at_epoch"] = 0
        stale_result = build_shadow_decisions(aggregate, stale, policy, now_epoch=100)
        self.assertEqual(stale_result[0]["reason"], "candidate_snapshot_stale")
        future = self.candidate_snapshot([candidate()])
        future["observed_at_epoch"] = 101
        future_result = build_shadow_decisions(aggregate, future, policy, now_epoch=100)
        self.assertEqual(future_result[0]["reason"], "candidate_snapshot_future")

    def test_shadow_refuses_truncated_candidate_inventory(self):
        aggregate = self.aggregate_with_ready_cost()
        snapshot = self.candidate_snapshot([candidate()])
        snapshot["requests_truncated"] = True
        decisions = build_shadow_decisions(
            aggregate,
            snapshot,
            policy_from_mapping(policy_config()),
            now_epoch=100,
        )
        self.assertEqual(decisions[0]["status"], "not_evaluated")
        self.assertEqual(decisions[0]["reason"], "candidate_snapshot_truncated")

    def test_shadow_derives_active_resource_load_and_target_locks(self):
        aggregate = self.aggregate_with_ready_cost()
        active = candidate("active-1", target_id=TARGET_ID, mutates_target=True)
        decisions = build_shadow_decisions(
            aggregate,
            self.candidate_snapshot(
                [candidate("req-1", target_id=TARGET_ID, mutates_target=True)],
                active_requests=[active],
            ),
            policy_from_mapping(policy_config()),
            now_epoch=100,
        )
        self.assertEqual(decisions[0]["status"], "deferred")
        self.assertEqual(decisions[0]["reason"], "target_mutation_already_in_flight")

    def test_shadow_refuses_to_guess_active_cost_when_any_active_operation_lacks_samples(self):
        snapshots = [
            usage_snapshot(cost, operation=OPERATION)
            for cost in (1, 2, 3, 4)
        ] + [
            usage_snapshot(cost, operation="rest.issues.list")
            for cost in (1, 2, 3, 4, 10)
        ]
        aggregate = aggregate_usage_snapshots(
            snapshots,
            now_epoch=100,
            snapshot_max_age_seconds=30,
            cost_sample_max_age_seconds=50,
        )
        active = candidate("active-1", operation=OPERATION)
        current = candidate("req-1", operation="rest.issues.list", mutates_target=False)
        decisions = build_shadow_decisions(
            aggregate,
            self.candidate_snapshot([current], active_requests=[active]),
            policy_from_mapping(policy_config()),
            now_epoch=100,
        )
        self.assertEqual(decisions[0]["status"], "not_evaluated")
        self.assertEqual(decisions[0]["reason"], "active_cost_samples_insufficient")

    def test_shadow_refuses_to_guess_cost_before_minimum_sample_count(self):
        aggregate = aggregate_usage_snapshots(
            [usage_snapshot(cost) for cost in (1, 2, 3, 4)],
            now_epoch=100,
            snapshot_max_age_seconds=30,
            cost_sample_max_age_seconds=50,
        )
        decisions = build_shadow_decisions(
            aggregate,
            self.candidate_snapshot([candidate()]),
            policy_from_mapping(policy_config()),
            now_epoch=100,
        )
        self.assertEqual(decisions[0]["status"], "not_evaluated")
        self.assertEqual(decisions[0]["reason"], "insufficient_cost_samples")

    def test_shadow_requires_hashed_target_and_explicit_mutation_classification(self):
        aggregate = self.aggregate_with_ready_cost()
        policy = policy_from_mapping(policy_config())
        raw_target = candidate(target_id="owner/private-repo")
        missing_mutation = candidate("req-2")
        del missing_mutation["mutates_target"]
        decisions = build_shadow_decisions(
            aggregate,
            self.candidate_snapshot([raw_target, missing_mutation]),
            policy,
            now_epoch=100,
        )
        by_id = {item["request_id"]: item for item in decisions}
        self.assertEqual(by_id["req-1"]["reason"], "missing_or_unhashed_target_id")
        self.assertEqual(by_id["req-2"]["reason"], "missing_mutation_classification")

    def test_shadow_respects_global_secondary_cooldown(self):
        aggregate = self.aggregate_with_ready_cost()
        aggregate["secondary_cooldown_until_epoch"] = 150
        decisions = build_shadow_decisions(
            aggregate,
            self.candidate_snapshot([candidate()]),
            policy_from_mapping(policy_config()),
            now_epoch=100,
        )
        self.assertEqual(decisions[0]["status"], "deferred")
        self.assertEqual(decisions[0]["reason"], "secondary_rate_limit_cooldown")
        self.assertEqual(decisions[0]["retry_at_epoch"], 150)

    def test_policy_configuration_requires_every_resource_reserve(self):
        invalid = policy_config()
        invalid["resource_reserve_units"].pop("unknown")
        with self.assertRaisesRegex(ValueError, "incomplete or invalid"):
            policy_from_mapping(invalid)

    def test_graphql_mutation_requires_trusted_classification(self):
        aggregate = aggregate_usage_snapshots(
            [
                usage_snapshot(
                    cost,
                    operation="graphql.request",
                    resource_class="graphql_points",
                    generated_at=99,
                    observed_at=99,
                )
                for cost in (1, 2, 3, 4, 10)
            ],
            now_epoch=100,
            snapshot_max_age_seconds=30,
            cost_sample_max_age_seconds=50,
        )
        graphql_candidate = candidate(
            operation="graphql.request",
            resource_class="graphql_points",
            graphql_mutation=True,
        )
        decisions = build_shadow_decisions(
            aggregate,
            self.candidate_snapshot([graphql_candidate]),
            policy_from_mapping(policy_config()),
            now_epoch=100,
        )
        self.assertEqual(decisions[0]["status"], "admitted")
        missing = candidate(
            "req-2",
            operation="graphql.request",
            resource_class="graphql_points",
        )
        decisions = build_shadow_decisions(
            aggregate,
            self.candidate_snapshot([missing]),
            policy_from_mapping(policy_config()),
            now_epoch=100,
        )
        self.assertEqual(decisions[0]["reason"], "missing_graphql_mutation_classification")


if __name__ == "__main__":
    unittest.main()
