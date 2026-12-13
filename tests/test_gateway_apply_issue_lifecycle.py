from __future__ import annotations

from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class GatewayApplyIssueLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = (ROOT / ".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")

    def test_successful_result_is_closed_only_after_comment_publication(self):
        step = self.workflow.split("      - name: Close the source Issue after a publishable successful result", 1)[1].split("\n      - name:", 1)[0]
        self.assertIn("always() && steps.publish-result.outcome == 'success'", step)
        self.assertIn("close_reason_for_result(result.get(\"status\"))", step)
        self.assertIn('"state=closed"', step)

    def test_deterministic_terminal_failure_is_closed_after_failure_comment_publication(self):
        step = self.workflow.split("      - name: Close the source Issue after a deterministic terminal failure", 1)[1].split("\n  privacy-cleanup:", 1)[0]
        self.assertIn("always()", step)
        self.assertIn("steps.publish-failure.outcome == 'success'", step)
        self.assertIn("steps.execute.outcome == 'failure'", step)
        self.assertIn("steps.execute.outputs.error_retryable != 'true'", step)
        self.assertIn('["EXECUTOR_REJECTED","VALIDATION_FAILED","NOT_FOUND","FORBIDDEN","UNAUTHENTICATED","CONFLICT"]', step)
        self.assertIn("-f state_reason=completed", step)

    def test_retryable_or_ambiguous_failures_are_not_closed(self):
        step = self.workflow.split("      - name: Close the source Issue after a deterministic terminal failure", 1)[1].split("\n  privacy-cleanup:", 1)[0]
        self.assertNotIn("RATE_LIMITED", step)
        self.assertNotIn("EXECUTOR_OUTCOME_AMBIGUOUS", step)
        self.assertNotIn("POST_EXECUTION_FAILURE", step)
        self.assertNotIn("EXECUTOR_FAILURE_UNCLASSIFIED", step)
        self.assertNotIn("PRE_EXECUTION_FAILURE", step)

    def test_publication_failure_cannot_trigger_terminal_close(self):
        success = self.workflow.split("      - name: Close the source Issue after a publishable successful result", 1)[1].split("\n      - name:", 1)[0]
        failure = self.workflow.split("      - name: Close the source Issue after a deterministic terminal failure", 1)[1].split("\n  privacy-cleanup:", 1)[0]
        self.assertIn("steps.publish-result.outcome == 'success'", success)
        self.assertIn("steps.publish-failure.outcome == 'success'", failure)


if __name__ == "__main__":
    unittest.main()
