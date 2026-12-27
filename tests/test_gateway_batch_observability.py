from __future__ import annotations

import copy
import unittest

from gateway.batch_observability import (
    BatchUsageError,
    aggregate_api_usage,
    canonical_digest,
    end_to_end_capacity_qualification,
    normalize_api_usage_snapshot,
)


def snapshot(*, elapsed_ms=12, remaining=1000):
    return {
        "schema_version": 4,
        "generated_at_epoch": 1798360000,
        "operation": "rest.repository.metadata.get",
        "operation_variant": "default",
        "capability_id": "GH-012",
        "request_count": 1,
        "elapsed_ms": elapsed_ms,
        "groups": [{
            "credential_kind": "installation",
            "api_family": "rest",
            "method": "GET",
            "route_family": "repos/{owner}/{repo}",
            "status_class": "2xx",
            "rate_limit_resource": "core",
            "resource_class": "rest_core",
            "secondary_rate_limit": False,
            "count": 1,
            "elapsed_ms": elapsed_ms,
            "observed_cost_units": 1,
            "cost_units_known_count": 1,
        }],
        "rate_limits": [{
            "credential_kind": "installation",
            "resource_class": "rest_core",
            "resource": "core",
            "observed_at_epoch": 1798360000,
            "remaining_units": remaining,
            "reset_at_epoch": 1798363600,
            "secondary_rate_limit": False,
        }],
    }


class GatewayBatchObservabilityTests(unittest.TestCase):
    def normalized(self, value=None):
        return normalize_api_usage_snapshot(
            snapshot() if value is None else value,
            expected_operation="rest.repository.metadata.get",
        )

    def test_normalizes_schema_v4_to_allowlisted_aggregate(self):
        value = snapshot()
        value["unexpected_payload"] = {"private": "must not survive"}
        normalized = self.normalized(value)
        self.assertEqual(normalized["schema_version"], 4)
        self.assertEqual(normalized["request_count"], 1)
        self.assertNotIn("unexpected_payload", normalized)
        self.assertNotIn("generated_at_epoch", normalized)

    def test_rejects_wrong_operation_and_schema(self):
        value = snapshot()
        value["operation"] = "rest.repository.metadata.update"
        with self.assertRaises(BatchUsageError):
            self.normalized(value)
        value = snapshot()
        value["schema_version"] = 3
        with self.assertRaises(BatchUsageError):
            self.normalized(value)

    def test_rejects_unallowlisted_rate_limit_fields(self):
        value = snapshot()
        value["rate_limits"][0]["authorization"] = "Bearer secret"
        with self.assertRaises(BatchUsageError):
            self.normalized(value)

    def test_rejects_invalid_counts_and_duplicate_groups(self):
        value = snapshot()
        value["request_count"] = True
        with self.assertRaises(BatchUsageError):
            self.normalized(value)
        value = snapshot()
        value["groups"].append(copy.deepcopy(value["groups"][0]))
        with self.assertRaises(BatchUsageError):
            self.normalized(value)

    def test_aggregate_sums_resource_demand_and_uses_latest_rate_limit_snapshot(self):
        first = self.normalized(snapshot(elapsed_ms=12, remaining=1000))
        second = self.normalized(snapshot(elapsed_ms=20, remaining=900))
        second["rate_limits"][0]["observed_at_epoch"] += 1
        report = aggregate_api_usage(
            [first, second],
            logical_request_count=2,
            missing_usage_count=0,
        )
        self.assertTrue(report["telemetry_complete"])
        self.assertFalse(report["secondary_rate_limit_observed"])
        self.assertEqual(report["elapsed_ms_semantics"], "sum_of_per_request_http_elapsed_ms_not_wall_clock")
        self.assertEqual(report["request_count"], 2)
        self.assertEqual(report["elapsed_ms"], 32)
        self.assertEqual(report["groups"][0]["count"], 2)
        self.assertEqual(report["groups"][0]["observed_cost_units"], 2)
        self.assertEqual(report["rate_limits"][0]["remaining_units"], 900)

    def test_missing_or_zero_request_snapshots_do_not_qualify_capacity(self):
        valid = self.normalized()
        missing = aggregate_api_usage(
            [valid],
            logical_request_count=2,
            missing_usage_count=1,
        )
        self.assertFalse(missing["telemetry_complete"])
        zero = self.normalized(snapshot())
        zero["request_count"] = 0
        zero["groups"] = []
        zero_report = aggregate_api_usage(
            [zero],
            logical_request_count=1,
            missing_usage_count=0,
        )
        self.assertFalse(zero_report["telemetry_complete"])

    def test_usage_digest_is_deterministic(self):
        value = self.normalized()
        self.assertEqual(canonical_digest(value), canonical_digest(copy.deepcopy(value)))


class EndToEndCapacityQualificationTests(unittest.TestCase):
    def qualify(self, *, count=100, seconds=60, telemetry=True, succeeded=None, failed=0, unresolved=0, secondary=False):
        admitted = "2026-12-27T00:00:00Z"
        readback = f"2026-12-27T00:{seconds // 60:02d}:{seconds % 60:02d}Z"
        return end_to_end_capacity_qualification(
            admitted_at=admitted,
            terminal_state_readback_at=readback,
            logical_request_count=count,
            telemetry_complete=telemetry,
            succeeded_count=count if succeeded is None else succeeded,
            failed_count=failed,
            unresolved_count=unresolved,
            secondary_rate_limit_observed=secondary,
        )

    def test_exactly_100_requests_per_minute_qualifies(self):
        report = self.qualify(seconds=60)
        self.assertTrue(report["capacity_qualified"])
        self.assertEqual(report["end_to_end_elapsed_ms"], 60_000)
        self.assertEqual(report["observed_requests_per_minute"], 100.0)
        self.assertEqual(report["capacity_qualification_reasons"], [])

    def test_aggregate_api_time_does_not_override_end_to_end_window(self):
        report = self.qualify(seconds=61)
        self.assertFalse(report["capacity_qualified"])
        self.assertEqual(report["observed_requests_per_minute"], 98.36)
        self.assertIn("END_TO_END_RATE_BELOW_100_PER_MINUTE", report["capacity_qualification_reasons"])

    def test_rounding_cannot_turn_a_subthreshold_rate_into_a_pass(self):
        report = end_to_end_capacity_qualification(
            admitted_at="2026-12-27T00:00:00.000Z",
            terminal_state_readback_at="2026-12-27T00:01:00.001Z",
            logical_request_count=100,
            telemetry_complete=True,
            succeeded_count=100,
            failed_count=0,
            unresolved_count=0,
            secondary_rate_limit_observed=False,
        )
        self.assertEqual(report["observed_requests_per_minute"], 100.0)
        self.assertFalse(report["capacity_qualified"])
        self.assertIn("END_TO_END_RATE_BELOW_100_PER_MINUTE", report["capacity_qualification_reasons"])

    def test_small_safety_cohorts_are_not_capacity_qualified(self):
        report = self.qualify(count=20, seconds=1)
        self.assertFalse(report["capacity_qualified"])
        self.assertIn("COHORT_BELOW_100_LOGICAL_REQUESTS", report["capacity_qualification_reasons"])

    def test_incomplete_telemetry_secondary_limits_and_nonterminal_results_fail(self):
        cases = (
            {"telemetry": False},
            {"secondary": True},
            {"succeeded": 99},
            {"failed": 1, "succeeded": 99},
            {"unresolved": 1, "succeeded": 99},
        )
        for values in cases:
            with self.subTest(values=values):
                report = self.qualify(**values)
                self.assertFalse(report["capacity_qualified"])

    def test_readback_before_admission_is_rejected(self):
        with self.assertRaisesRegex(BatchUsageError, "cannot precede"):
            end_to_end_capacity_qualification(
                admitted_at="2026-12-27T00:01:00Z",
                terminal_state_readback_at="2026-12-27T00:00:00Z",
                logical_request_count=100,
                telemetry_complete=True,
                succeeded_count=100,
                failed_count=0,
                unresolved_count=0,
                secondary_rate_limit_observed=False,
            )


if __name__ == "__main__":
    unittest.main()
