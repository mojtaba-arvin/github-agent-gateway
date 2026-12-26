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
        self.assertIn("close_reason_for_result(result.get(\"status\"), result)", step)
        self.assertIn('"state=closed"', step)
        self.assertNotIn('gateway-request', step)
        self.assertNotIn('labels?per_page=100', step)
        self.assertIn('state_reason={reason}', step)
        queue_script = (ROOT / "scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        reconciliation = queue_script.split("reconciled=terminal_record", 1)[1].split('if scan_mode=="manual_review"', 1)[0]
        self.assertIn('issue_labels=issue.get("labels",[])', reconciliation)
        close_function = queue_script.split("def close_terminal_issue", 1)[1].split("def lease_run_action", 1)[0]
        self.assertIn('"gateway-request"', close_function)

    def test_deterministic_terminal_failure_is_closed_after_failure_comment_publication(self):
        step = self.workflow.split("      - name: Close the source Issue after a deterministic terminal failure", 1)[1].split("\n      - name:", 1)[0]
        self.assertIn("steps.publish-failure.outcome == 'success'", step)
        self.assertIn("steps.execute.outcome == 'failure'", step)
        self.assertIn("steps.atomic-claim.outcome == 'failure'", step)
        self.assertIn("close_reason_for_failure(", step)
        self.assertNotIn("gateway-request", step)
        self.assertNotIn("labels?per_page=100", step)
        self.assertIn("ERROR_CATEGORY:", step)
        self.assertIn("ERROR_RETRYABLE:", step)
    def test_atomic_claim_duplicates_close_as_not_planned(self):
        step = self.workflow.split("      - name: Close the source Issue after a deterministic terminal failure", 1)[1].split("\n      - name:", 1)[0]
        self.assertIn("steps.atomic-claim.outputs.error_category", step)
        self.assertIn("state_reason={reason}", step)

    def test_ambiguous_atomic_claim_failures_are_quarantined_without_replay(self):
        step = self.workflow.split("      - name: Quarantine ambiguous atomic-claim failures", 1)[1].split("\n  privacy-cleanup:", 1)[0]
        self.assertIn("steps.atomic-claim.outcome == 'failure'", step)
        self.assertNotIn("gateway-reconciliation-required", step)
        self.assertIn("gateway-request", step)
        self.assertIn("MANUAL_REVIEW_REQUIRED", step)
        self.assertIn('"retry_authorized":False', step)
        self.assertIn("DUPLICATE_IDEMPOTENCY_KEY", step)
        self.assertIn("DUPLICATE_REQUEST_ID", step)

    def test_quarantine_diagnosis_is_bound_to_the_exact_request(self):
        step = self.workflow.split("      - name: Quarantine ambiguous atomic-claim failures", 1)[1].split("\n  privacy-cleanup:", 1)[0]
        for field in ('"request_id":os.environ["REQUEST_ID"]', '"request_digest":os.environ["REQUEST_DIGEST"]', '"repository":os.environ["TARGET_REPOSITORY"]'):
            with self.subTest(field=field):
                self.assertIn(field, step)

    def test_retryable_or_ambiguous_failures_are_not_closed(self):
        step = self.workflow.split("      - name: Close the source Issue after a deterministic terminal failure", 1)[1].split("\n  privacy-cleanup:", 1)[0]
        self.assertIn("close_reason_for_failure(", step)
        self.assertIn("steps.publish-failure.outcome == 'success'", step)

    def test_stale_preconditions_publish_resubmission_guidance_and_close_as_not_planned(self):
        step = self.workflow.split("      - name: Explain safe resubmission after a stale precondition", 1)[1].split(
            "\n      - name:", 1
        )[0]
        self.assertIn("steps.publish-result.outcome == 'success'", step)
        self.assertIn("STALE_HEAD", step)
        self.assertIn("Observed current SHA", step)
        self.assertIn("new request_id", step)
        self.assertIn("/gateway retry", step)

    def test_unconfirmed_error_results_keep_request_index_for_finalization(self):
        step = self.workflow.split("      - name: Quarantine unconfirmed mutation result", 1)[1].split(
            "\n      - name:", 1
        )[0]
        self.assertIn("close_reason_for_result", step)
        self.assertNotIn("gateway-reconciliation-required", step)
        self.assertIn("gateway-request", step)

    def test_publication_failure_cannot_trigger_terminal_close(self):
        success = self.workflow.split("      - name: Close the source Issue after a publishable successful result", 1)[1].split("\n      - name:", 1)[0]
        failure = self.workflow.split("      - name: Close the source Issue after a deterministic terminal failure", 1)[1].split("\n  privacy-cleanup:", 1)[0]
        self.assertIn("steps.publish-result.outcome == 'success'", success)
        self.assertIn("steps.publish-failure.outcome == 'success'", failure)


if __name__ == "__main__":
    unittest.main()
