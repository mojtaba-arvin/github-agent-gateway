from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.benchmark_queue_comment_reads import comment_signature, parity_diagnostics, percentile, run_iteration, summarize, write_summary


class QueueCommentBenchmarkTests(unittest.TestCase):
    def test_comment_signature_is_order_independent_and_does_not_expose_bodies(self):
        first = [{"id": 2, "body": "private body"}, {"id": 1, "body": "another body"}]
        second = list(reversed(first))
        signature = comment_signature(first)
        self.assertEqual(signature, comment_signature(second))
        self.assertNotIn("private body", repr(signature))
        self.assertNotIn("another body", repr(signature))

    def test_parity_diagnostics_identify_exact_comment_ids_without_bodies(self):
        baseline = [
            {"id": 10, "body": "private baseline text"},
            {"id": 11, "body": "same text"},
            {"id": 12, "body": "old body"},
        ]
        optimized = [
            {"id": 11, "body": "same text"},
            {"id": 12, "body": "new body"},
            {"id": 13, "body": "unexpected private text"},
        ]
        detail = parity_diagnostics(baseline, optimized, 456, 2)
        self.assertEqual(detail["issue_number"], 456)
        self.assertEqual(detail["missing_comment_ids"], [10])
        self.assertEqual(detail["unexpected_comment_ids"], [13])
        self.assertEqual(detail["body_hash_mismatch_comment_ids"], [12])
        rendered = repr(detail)
        self.assertNotIn("private baseline text", rendered)
        self.assertNotIn("unexpected private text", rendered)
        self.assertNotIn("old body", rendered)

    def test_parity_diagnostics_return_none_for_identical_comment_sets(self):
        comments = [{"id": 10, "body": "same"}]
        self.assertIsNone(parity_diagnostics(comments, list(comments), 456, 1))

    def test_percentile_uses_nearest_rank(self):
        self.assertEqual(percentile([1, 2, 3, 4, 5], 0.95), 5)
        self.assertEqual(percentile([1, 2, 3, 4, 5], 0.50), 3)

    def test_run_iteration_reads_graphql_error_counters_from_metrics(self):
        import scripts.benchmark_queue_comment_reads as benchmark

        cohort = [{"number": 456}]
        comments = [{"id": 10, "body": "same"}]

        def load_comments(*args):
            benchmark.queue.METRICS["graphql_comment_batches"] = 1
            benchmark.queue.METRICS["graphql_comment_errors"] = 0
            benchmark.queue.METRICS["rate_limit_responses"] = 0
            return {456: comments}

        with patch.object(benchmark.queue, "pages", return_value=comments), \
             patch.object(benchmark.queue, "load_issue_comments", side_effect=load_comments):
            result = run_iteration("token", "owner", "repo", "owner/repo", "123", cohort)

        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["parity_mismatches"], 0)
        self.assertEqual(result["optimized"]["graphql_errors"], 0)
        self.assertEqual(result["optimized"]["rate_limit_responses"], 0)

    def test_summary_reports_same_cohort_reduction_and_parity(self):
        cohort = [{"number": 10}, {"number": 11}]
        samples = [
            {
                "baseline": {"elapsed_ms": 100, "comment_reads": 10},
                "optimized": {"elapsed_ms": 40, "comment_reads": 4, "graphql_batches": 2,
                              "rest_comment_pages": 2, "fallback_issues": 1, "graphql_cost": 8,
                              "graphql_errors": 0, "rate_limit_responses": 0},
                "parity_mismatches": 0,
            },
            {
                "baseline": {"elapsed_ms": 120, "comment_reads": 10},
                "optimized": {"elapsed_ms": 50, "comment_reads": 4, "graphql_batches": 2,
                              "rest_comment_pages": 2, "fallback_issues": 1, "graphql_cost": 8,
                              "graphql_errors": 0, "rate_limit_responses": 0},
                "parity_mismatches": 0,
            },
        ]
        result = summarize(samples, cohort)
        self.assertEqual(result["cohort_size"], 2)
        self.assertEqual(result["parity_mismatches"], 0)
        self.assertEqual(result["comment_read_reduction_percent"], 60.0)

    def test_failed_parity_summary_is_persisted_before_acceptance_failure(self):
        details = [{
            "issue_number": 456,
            "iteration": 2,
            "missing_comment_ids": [10],
            "unexpected_comment_ids": [13],
            "body_hash_mismatch_comment_ids": [12],
        }]
        result = {
            "status": "failed",
            "cohort_size": 56,
            "cohort_sha256": "a" * 64,
            "iterations": 5,
            "parity_mismatches": 1,
            "parity_mismatch_details": details,
            "comment_read_reduction_percent": 78.57,
            "baseline": {
                "comment_reads_median": 100, "comment_reads_p95": 100,
                "elapsed_ms_median": 1000, "elapsed_ms_p95": 1000,
            },
            "optimized": {
                "comment_reads_median": 21, "comment_reads_p95": 21,
                "elapsed_ms_median": 500, "elapsed_ms_p95": 500,
                "graphql_batches_median": 4, "rest_fallback_pages_median": 2,
                "graphql_errors": 0, "rate_limit_responses": 0,
            },
        }
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": ""}):
            output = Path(temporary) / "nested" / "queue-comment-benchmark.json"
            write_summary(result, output)
            self.assertTrue(output.is_file())
            self.assertGreater(output.stat().st_size, 0)
            persisted = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(persisted["status"], "failed")
        self.assertEqual(persisted["parity_mismatch_details"], details)

    def test_benchmark_workflow_is_read_only_and_retains_aggregate_artifact(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/gateway-queue-comment-benchmark.yml").read_text(encoding="utf-8")
        self.assertIn("contents: read", workflow)
        self.assertIn("issues: read", workflow)
        self.assertNotIn("issues: write", workflow)
        self.assertIn("retention-days: 30", workflow)
        self.assertIn("if: always()", workflow)
        self.assertIn("Preserve a diagnostic record when the benchmark exits before writing results", workflow)
        self.assertIn("python -c", workflow)
        self.assertNotIn("python - <<'PY'", workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("run-name: Gateway Queue Comment Benchmark / ${{ inputs.gateway_request_id || github.run_number }}", workflow)
        self.assertIn("gateway_request_id:", workflow)
        self.assertIn("Correlation ID injected by the protected Gateway", workflow)


if __name__ == "__main__":
    unittest.main()
