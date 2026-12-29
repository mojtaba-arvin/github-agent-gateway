from __future__ import annotations

import copy
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from gateway.batch_observability import canonical_digest as usage_digest, normalize_api_usage_snapshot
from scripts.finalize_gateway_batch import (
    build_finalization_report,
    digest,
    resolve_source_run_identity,
    verify_completed_source_artifacts,
)
from scripts.verify_gateway_batch_finalization import validate_report

ROOT = Path(__file__).resolve().parents[1]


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


    def test_missing_stage_timing_is_explicitly_incomplete_not_zero(self):
        report = self.make_report()
        timing = report["stage_timing"]
        self.assertFalse(timing["complete"])
        self.assertEqual(timing["reasons"], ["STAGE_TIMING_NOT_COLLECTED"])
        self.assertIsNone(timing["admission_to_terminal_readback_ms"])
        validate_report(report)

    def test_stage_timing_rejects_target_identity_fields(self):
        report = self.make_report()
        tampered = dict(report)
        tampered["stage_timing"] = {
            "schema_version": 1,
            "complete": False,
            "reasons": ["STAGE_TIMING_UNAVAILABLE"],
            "admission": {"repository": "owner/private-repo"},
            "apply": None,
            "worker_shards": [],
            "finalizer": None,
            "admission_to_terminal_readback_ms": None,
            "admission_to_first_worker_start_ms": None,
            "worker_start_skew_ms": None,
        }
        with self.assertRaisesRegex(SystemExit, "target or request identity"):
            validate_report(tampered)




class FinalizationOnlyRecoveryTests(unittest.TestCase):
    def make_evidence(self, *, telemetry_status="present"):
        raw_usage = {
            "schema_version": 4,
            "generated_at_epoch": 1798360000,
            "operation": "rest.repository.metadata.get",
            "operation_variant": "default",
            "capability_id": "GH-012",
            "request_count": 1,
            "elapsed_ms": 12,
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
                "elapsed_ms": 12,
                "observed_cost_units": 1,
                "cost_units_known_count": 1,
            }],
            "rate_limits": [{
                "credential_kind": "installation",
                "resource_class": "rest_core",
                "resource": "core",
                "observed_at_epoch": 1798360000,
                "remaining_units": 1000,
                "reset_at_epoch": 1798363600,
                "secondary_rate_limit": False,
            }],
        }
        normalized = normalize_api_usage_snapshot(
            raw_usage,
            expected_operation="rest.repository.metadata.get",
        )
        evidence = {
            "request_id": "gateway-batch-20261228-abcd1234-001",
            "request_digest": "sha256:" + "a" * 64,
            "operation": "rest.repository.metadata.get",
            "status": "succeeded",
            "raw_result_digest": "sha256:" + "b" * 64,
            "error_code": "",
            "api_usage_status": telemetry_status,
            "api_usage_digest": usage_digest(normalized) if telemetry_status == "present" else "",
        }
        result = {
            **evidence,
            "worker_id": "batch-worker-001",
            "result_digest": digest(evidence),
            "completed_at": "2026-12-28T19:46:31Z",
            "api_usage": raw_usage if telemetry_status == "present" else None,
        }
        state = {
            "status": "completed",
            "batch_id": "gateway-batch-20261228-abcd1234",
            "manifest_digest": "sha256:" + "c" * 64,
            "finalized_at": "2026-12-28T19:46:31Z",
            "subrequests": [{
                "request_id": evidence["request_id"],
                "repository": "owner/repo-one",
                "operation": evidence["operation"],
                "request_digest": evidence["request_digest"],
                "status": "succeeded",
                "worker_id": "",
                "result_worker_id": "batch-worker-001",
                "result_digest": result["result_digest"],
                "completed_at": result["completed_at"],
            }],
        }
        artifact = {
            "schema_version": 1,
            "batch_id": state["batch_id"],
            "manifest_digest": state["manifest_digest"],
            "issue_number": 18831,
            "dispatch_run_id": 52371334398,
            "dispatch_run_attempt": 1,
            "repository": "owner/repo-one",
            "worker_id": "batch-worker-001",
            "results": [result],
        }
        return state, artifact, normalized

    def test_completed_source_artifacts_are_verified_without_mutating_state(self):
        state, artifact, normalized = self.make_evidence()
        before = copy.deepcopy(state)
        usage = verify_completed_source_artifacts(
            state,
            [artifact],
            False,
            issue_number=18831,
            run_id=52371334398,
            run_attempt=1,
        )
        self.assertEqual(usage, {state["subrequests"][0]["request_id"]: normalized})
        self.assertEqual(state, before)

    def test_finalization_only_recovery_rejects_missing_duplicate_and_wrong_run_artifacts(self):
        state, artifact, _ = self.make_evidence()
        cases = (
            ([], False, 52371334398),
            ([artifact, artifact], False, 52371334398),
            ([artifact], False, 52371334399),
            ([artifact], True, 52371334398),
        )
        for artifacts, invalid, run_id in cases:
            with self.subTest(artifacts=len(artifacts), invalid=invalid, run_id=run_id):
                with self.assertRaises(RuntimeError):
                    verify_completed_source_artifacts(
                        state,
                        artifacts,
                        invalid,
                        issue_number=18831,
                        run_id=run_id,
                        run_attempt=1,
                    )

    def test_finalization_only_recovery_rejects_mismatched_result_digest(self):
        state, artifact, _ = self.make_evidence()
        artifact["results"][0]["result_digest"] = "sha256:" + "d" * 64
        with self.assertRaisesRegex(RuntimeError, "does not match terminal batch state"):
            verify_completed_source_artifacts(
                state,
                [artifact],
                False,
                issue_number=18831,
                run_id=52371334398,
                run_attempt=1,
            )

    def test_invalid_usage_telemetry_does_not_invalidate_verified_read_result(self):
        state, artifact, _ = self.make_evidence(telemetry_status="invalid")
        usage = verify_completed_source_artifacts(
            state,
            [artifact],
            False,
            issue_number=18831,
            run_id=52371334398,
            run_attempt=1,
        )
        self.assertEqual(usage, {})

    def test_finalizer_exposes_explicit_finalization_only_flag(self):
        completed = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "finalize_gateway_batch.py"), "--help"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("--finalization-only", completed.stdout)


if __name__ == "__main__":
    unittest.main()
