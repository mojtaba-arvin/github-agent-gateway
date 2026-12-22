from __future__ import annotations

from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/gateway-inbox-apply.yml"


class GatewayApplyPreflightRetryTests(unittest.TestCase):
    def setUp(self):
        self.workflow = WORKFLOW.read_text(encoding="utf-8")

    def test_source_issue_read_retries_transient_github_5xx(self):
        request_step = self.workflow.split("id: request", 1)[1].split("      - name: Validate envelope", 1)[0]
        self.assertIn("attempt=1", request_step)
        self.assertIn("500|502|503|504", request_step)
        self.assertIn("attempt < 3", request_step)
        self.assertIn("error_category=UPSTREAM_ERROR", request_step)
        self.assertIn("error_code=GITHUB_UPSTREAM_ERROR", request_step)
        self.assertIn("error_stage=source_issue_read", request_step)
        self.assertIn("error_retryable=true", request_step)

    def test_upstream_preflight_failure_is_queued_without_executor_dispatch(self):
        queue_step = self.workflow.split("id: queue-upstream-retry", 1)[1].split("      - name: Publish a sanitized failure result", 1)[0]
        self.assertIn("steps.request.outputs.error_category == 'UPSTREAM_ERROR'", queue_step)
        self.assertIn("steps.request.outputs.error_retryable == 'true'", queue_step)
        self.assertIn('"retry_safe":True', queue_step)
        self.assertIn('"upstream_error"', queue_step)
        self.assertIn('labels[]=gateway-request', queue_step)
        self.assertIn('issues/$ISSUE_NUMBER/comments', queue_step)

    def test_failure_result_consumes_preflight_diagnostics_when_queueing_fails(self):
        failure_step = self.workflow.split("id: publish-failure", 1)[1].split("      - name: Check out the current protected lifecycle policy", 1)[0]
        self.assertIn("steps.request.outputs.error_category", failure_step)
        self.assertIn("steps.request.outputs.error_http_status", failure_step)
        self.assertIn("steps.request.outputs.error_retryable", failure_step)
        self.assertIn("steps.request.outputs.error_summary", failure_step)
        self.assertIn("steps.queue-upstream-retry.outcome != 'success'", failure_step)


if __name__ == "__main__":
    unittest.main()
