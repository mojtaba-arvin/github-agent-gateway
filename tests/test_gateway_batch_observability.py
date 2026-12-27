from __future__ import annotations

import copy
import unittest

from gateway.batch_observability import (
    BatchUsageError,
    aggregate_api_usage,
    canonical_digest,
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
        self.assertTrue(report["capacity_qualified"])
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
        self.assertFalse(missing["capacity_qualified"])
        zero = self.normalized(snapshot())
        zero["request_count"] = 0
        zero["groups"] = []
        zero_report = aggregate_api_usage(
            [zero],
            logical_request_count=1,
            missing_usage_count=0,
        )
        self.assertFalse(zero_report["capacity_qualified"])

    def test_usage_digest_is_deterministic(self):
        value = self.normalized()
        self.assertEqual(canonical_digest(value), canonical_digest(copy.deepcopy(value)))


if __name__ == "__main__":
    unittest.main()
