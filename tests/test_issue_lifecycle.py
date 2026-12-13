from __future__ import annotations

import unittest
from pathlib import Path

from gateway.issue_lifecycle import close_reason_for_result


class IssueLifecyclePolicyTests(unittest.TestCase):
    def test_only_success_closes_as_completed(self):
        self.assertEqual(close_reason_for_result("ok"), "completed")

    def test_explicit_cancellation_is_not_planned(self):
        self.assertEqual(close_reason_for_result("cancelled"), "not_planned")

    def test_execution_failures_remain_open(self):
        for status in ("error", "failed", "partial", "dispatched", "already_dispatched",
                       "dispatched_unmatched", "queued", "running", None, 7, {}):
            with self.subTest(status=status):
                self.assertIsNone(close_reason_for_result(status))

    def test_workflow_closes_only_published_deterministic_terminal_failures(self):
        workflow = Path(".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        failure_step = workflow.split(
            "      - name: Close the source Issue after a deterministic terminal failure", 1
        )[1].split("\n  privacy-cleanup:", 1)[0]
        self.assertIn("steps.publish-failure.outcome == 'success'", failure_step)
        self.assertIn("steps.execute.outputs.error_retryable != 'true'", failure_step)
        self.assertIn("EXECUTOR_REJECTED", failure_step)
        self.assertNotIn("RATE_LIMITED", failure_step)
        self.assertNotIn("EXECUTOR_OUTCOME_AMBIGUOUS", failure_step)
        self.assertNotIn("POST_EXECUTION_FAILURE", failure_step)
        queue = Path("scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn("from gateway.issue_lifecycle import close_reason_for_result", queue)
        self.assertIn("def close_terminal_issue", queue)


if __name__ == "__main__":
    unittest.main()
