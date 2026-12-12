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

    def test_workflow_does_not_close_published_failures(self):
        workflow = Path(".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        self.assertNotIn("Close the Issue after a published terminal failure", workflow)
        self.assertNotIn("from gateway.issue_lifecycle import close_reason_for_result", workflow)
        self.assertNotIn('reason="completed" if status=="ok" else "not_planned"', workflow)
        queue = Path("scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn("from gateway.issue_lifecycle import close_reason_for_result", queue)
        self.assertIn("def close_terminal_issue", queue)


if __name__ == "__main__":
    unittest.main()
