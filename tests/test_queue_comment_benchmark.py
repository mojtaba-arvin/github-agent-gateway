from __future__ import annotations

import unittest
from pathlib import Path

from scripts.benchmark_queue_comment_reads import comment_signature, percentile, summarize


class QueueCommentBenchmarkTests(unittest.TestCase):
    def test_comment_signature_is_order_independent_and_does_not_expose_bodies(self):
        first = [{"id": 2, "body": "private body"}, {"id": 1, "body": "another body"}]
        second = list(reversed(first))
        signature = comment_signature(first)
        self.assertEqual(signature, comment_signature(second))
        self.assertNotIn("private body", repr(signature))
        self.assertNotIn("another body", repr(signature))

    def test_percentile_uses_nearest_rank(self):
        self.assertEqual(percentile([1, 2, 3, 4, 5], 0.95), 5)
        self.assertEqual(percentile([1, 2, 3, 4, 5], 0.50), 3)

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

    def test_benchmark_workflow_is_read_only_and_retains_aggregate_artifact(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/gateway-queue-comment-benchmark.yml").read_text(encoding="utf-8")
        self.assertIn("contents: read", workflow)
        self.assertIn("issues: read", workflow)
        self.assertNotIn("issues: write", workflow)
        self.assertIn("retention-days: 30", workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("run-name: Gateway Queue Comment Benchmark / ${{ inputs.gateway_request_id || github.run_number }}", workflow)
        self.assertIn("gateway_request_id:", workflow)
        self.assertIn("Correlation ID injected by the protected Gateway", workflow)


if __name__ == "__main__":
    unittest.main()
