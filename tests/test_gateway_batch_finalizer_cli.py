from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from scripts.finalize_gateway_batch import build_finalization_report, resolve_source_run_identity
from scripts.verify_gateway_batch_finalization import validate_report


class FinalizerSourceRunIdentityTests(unittest.TestCase):
    def test_defaults_to_the_current_batch_apply_run(self):
        self.assertEqual(
            resolve_source_run_identity(None, None, {
                "GITHUB_RUN_ID": "52116432442",
                "GITHUB_RUN_ATTEMPT": "1",
            }),
            (52116432442, 1),
        )

    def test_accepts_an_exact_prior_source_run(self):
        self.assertEqual(
            resolve_source_run_identity(52116432442, 1, {
                "GITHUB_RUN_ID": "52117000000",
                "GITHUB_RUN_ATTEMPT": "2",
            }),
            (52116432442, 1),
        )

    def test_requires_source_run_id_and_attempt_together(self):
        with self.assertRaisesRegex(RuntimeError, "must be supplied together"):
            resolve_source_run_identity(52116432442, None, {
                "GITHUB_RUN_ID": "52117000000",
                "GITHUB_RUN_ATTEMPT": "1",
            })

    def test_rejects_non_integer_and_non_positive_source_identity(self):
        for run_id, attempt in ((True, 1), (52116432442, False), (0, 1), (52116432442, 0)):
            with self.subTest(run_id=run_id, attempt=attempt):
                with self.assertRaises(RuntimeError):
                    resolve_source_run_identity(run_id, attempt, {})

    def test_rejects_invalid_current_run_environment(self):
        with self.assertRaisesRegex(RuntimeError, "current workflow run identity is invalid"):
            resolve_source_run_identity(None, None, {
                "GITHUB_RUN_ID": "not-an-id",
                "GITHUB_RUN_ATTEMPT": "1",
            })


class FinalizerCapacityReportTests(unittest.TestCase):
    def make_report(self, *, count=100, seconds=60, succeeded=None, failed=0, unresolved=0):
        admitted = "2026-12-27T00:00:00Z"
        start = datetime.fromisoformat(admitted.replace("Z", "+00:00"))
        readback = (start + timedelta(seconds=seconds)).astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        state = {
            "status": "completed" if failed == 0 and unresolved == 0 else "manual_review",
            "batch_id": "gateway-batch-20261227-bf4a91d2",
            "manifest_digest": "sha256:" + "a" * 64,
            "final_result_digest": "sha256:" + "b" * 64,
            "admitted_at": admitted,
            "finalized_at": readback,
            "subrequests": (
                [{"status": "succeeded"} for _ in range(count if succeeded is None else succeeded)]
                + [{"status": "failed"} for _ in range(failed)]
                + [{"status": "unresolved"} for _ in range(unresolved)]
            ),
        }
        usage = {
            "schema_version": 1,
            "logical_request_count": count,
            "usage_snapshot_count": count,
            "missing_usage_count": 0,
            "zero_request_snapshot_count": 0,
            "request_count": count,
            "elapsed_ms": 38_485,
            "elapsed_ms_semantics": "sum_of_per_request_http_elapsed_ms_not_wall_clock",
            "groups": [],
            "rate_limits": [],
            "telemetry_complete": True,
            "secondary_rate_limit_observed": False,
        }
        return build_finalization_report(
            state,
            usage,
            run_id=52116432442,
            run_attempt=1,
            terminal_state_readback_at=readback,
        )

    def test_end_to_end_window_is_the_capacity_qualification_basis(self):
        report = self.make_report(seconds=60)
        self.assertTrue(report["capacity_qualified"])
        self.assertEqual(report["observed_requests_per_minute"], 100.0)
        self.assertEqual(report["schema_version"], 2)
        validate_report(report)

    def test_slow_terminal_readback_is_not_capacity_qualified_even_with_fast_api_time(self):
        report = self.make_report(seconds=60 * 60 * 3 + 49 * 60 + 9)
        self.assertEqual(report["api_usage"]["elapsed_ms"], 38_485)
        self.assertFalse(report["capacity_qualified"])
        self.assertLess(report["observed_requests_per_minute"], 1)
        validate_report(report)
        tampered = dict(report)
        tampered["capacity_qualified"] = True
        with self.assertRaisesRegex(SystemExit, "Capacity qualification"):
            validate_report(tampered)

    def test_small_safety_cohort_does_not_claim_100_per_minute(self):
        report = self.make_report(count=20, seconds=10)
        self.assertFalse(report["capacity_qualified"])
        self.assertIn("COHORT_BELOW_100_LOGICAL_REQUESTS", report["capacity_qualification_reasons"])
        validate_report(report)


if __name__ == "__main__":
    unittest.main()
