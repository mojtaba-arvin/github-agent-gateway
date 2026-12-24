import json
import os
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts.reconcile_gateway_manual_review import main, trusted_result_issue_number


class ManualReviewReconciliationTests(unittest.TestCase):
    def test_workflow_dispatch_runs_full_manual_review_scan(self):
        with patch.dict(os.environ, {
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GATEWAY_MANUAL_REVIEW_ISSUE_NUMBER": "123",
        }, clear=True), patch(
            "scripts.reconcile_gateway_manual_review.queue_main", return_value=0
        ) as queue:
            self.assertEqual(main(), 0)
            self.assertEqual(os.environ["QUEUE_SCAN_MODE"], "manual_review")
            self.assertNotIn("GATEWAY_MANUAL_REVIEW_ISSUE_NUMBER", os.environ)
            queue.assert_called_once_with()

    def test_manual_review_workflow_declares_gateway_correlated_dispatch(self):
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/gateway-inbox-manual-review.yml"
        content = workflow.read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", content)
        self.assertIn("gateway_request_id:", content)
        self.assertIn("source_issue_number:", content)
        self.assertIn("actor_id:", content)
        self.assertIn("actor_login:", content)
        self.assertIn("run-name: Gateway reconciliation / ${{ inputs.gateway_request_id }}", content)
        self.assertIn("mojtaba-repository-automation[bot]", content)
        self.assertIn("github-actions[bot]", content)
        self.assertIn("Recover closed terminal queue records", content)
        self.assertIn("QUEUE_SCAN_MODE: terminal_recovery", content)
        self.assertIn("default: manual_review", content)
        self.assertIn("reconciliation_generation", content)
        self.assertIn("inputs.reconciliation_generation || 'default'", content)
        self.assertIn("if: github.event_name == 'schedule' || (github.event_name == 'workflow_dispatch' && inputs.scan_mode == 'terminal_recovery')", content)
        self.assertIn("gateway_reconcile_issue_numbers:", content)
        self.assertIn("permission-actions: read", content)
        self.assertIn("GATEWAY_TARGET_READ_TOKEN", content)
        self.assertIn("!inputs.gateway_reconcile_issue_numbers", content)

    def test_manual_review_lifecycle_reconciliation_is_scheduled_and_scoped_to_exact_targets(self):
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/gateway-bootstrap-post-merge-audit.yml"
        content = workflow.read_text(encoding="utf-8")
        self.assertIn('cron: "*/15 * * * *"', content)
        self.assertIn("permission-contents: write", content)
        self.assertIn("permission-pull-requests: read", content)
        self.assertIn("permission-administration: read", content)
        self.assertIn("permission-actions: read", content)
        self.assertIn("matrix.kind == 'bootstrap_admin_audit'", content)
        self.assertIn("matrix.kind == 'workflow_cancel_reconcile'", content)
        self.assertIn("matrix.target_repository_name", content)
        self.assertIn("SOURCE_ISSUE_NUMBER", content)
        self.assertIn("python -m scripts.reconcile_bootstrap_post_merge_audit reconcile", content)

    def test_bootstrap_execution_mints_gateway_source_read_token_and_gates_dispatch_marker(self):
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/gateway-inbox-apply.yml"
        content = workflow.read_text(encoding="utf-8")
        self.assertIn("id: gateway-source-read-token", content)
        self.assertIn("permission-contents: read", content)
        self.assertIn("GATEWAY_DISCOVERY_TOKEN: ${{ steps.gateway-audit-read-token.outputs.token || steps.gateway-source-read-token.outputs.token || steps.gateway-app-token.outputs.token }}", content)
        self.assertIn("steps.gateway-source-read-token.outcome == 'success'", content)
        self.assertIn("steps.validate-request.outputs.operation == 'workflow.dispatch'", content)

    def test_workflow_dispatch_runs_exact_targeted_issue_batch(self):
        observed = []
        def capture():
            observed.append((
                os.environ.get("GATEWAY_MANUAL_REVIEW_ISSUE_NUMBER"),
                os.environ.get("QUEUE_SCAN_MODE"),
                os.environ.get("GATEWAY_RECONCILE_ISSUE_NUMBER"),
            ))
            return 0
        with patch.dict(os.environ, {
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GATEWAY_RECONCILE_ISSUE_NUMBERS": "13655,13656,14262",
        }, clear=True), patch(
            "scripts.reconcile_gateway_manual_review.queue_main", side_effect=capture
        ) as queue:
            self.assertEqual(main(), 0)
            self.assertEqual(observed, [
                ("13655", "manual_review", None),
                ("13656", "manual_review", None),
                ("14262", "manual_review", None),
            ])
            self.assertEqual(queue.call_count, 3)

    def test_schedule_runs_full_manual_review_scan(self):
        with patch.dict(os.environ, {
            "GITHUB_EVENT_NAME": "schedule",
            "GATEWAY_MANUAL_REVIEW_ISSUE_NUMBER": "123",
        }, clear=True), patch(
            "scripts.reconcile_gateway_manual_review.queue_main", return_value=0
        ) as queue:
            self.assertEqual(main(), 0)
            self.assertEqual(os.environ["QUEUE_SCAN_MODE"], "manual_review")
            self.assertNotIn("GATEWAY_MANUAL_REVIEW_ISSUE_NUMBER", os.environ)
            queue.assert_called_once_with()

    def test_issue_comment_targets_only_exact_trusted_gateway_result(self):
        event = {
            "comment": {
                "user": {"login": "mojtaba-repository-automation[bot]"},
                "body": "gateway-result:v1\\n{}",
            },
            "issue": {"number": 2960},
        }
        self.assertEqual(trusted_result_issue_number(event), 2960)

    def test_issue_comment_routes_to_exact_targeted_reconciliation(self):
        event = {
            "comment": {
                "user": {"login": "github-actions[bot]"},
                "body": "gateway-result:v1\\n{}",
            },
            "issue": {"number": 2960},
        }
        with tempfile.TemporaryDirectory() as tmp:
            event_path = Path(tmp) / "event.json"
            event_path.write_text(json.dumps(event), encoding="utf-8")
            with patch.dict(os.environ, {
                "GITHUB_EVENT_NAME": "issue_comment",
                "GITHUB_EVENT_PATH": str(event_path),
            }, clear=True), patch(
                "scripts.reconcile_gateway_manual_review.queue_main", return_value=0
            ) as queue:
                self.assertEqual(main(), 0)
                self.assertEqual(os.environ["QUEUE_SCAN_MODE"], "targeted_reconcile")
                self.assertEqual(os.environ["GATEWAY_RECONCILE_ISSUE_NUMBER"], "2960")
                self.assertNotIn("GATEWAY_MANUAL_REVIEW_ISSUE_NUMBER", os.environ)
                queue.assert_called_once_with()

    def test_legacy_github_actions_result_comments_remain_trusted(self):
        event = {
            "comment": {
                "user": {"login": "github-actions[bot]"},
                "body": "gateway-result:v1",
            },
            "issue": {"number": 2960},
        }
        self.assertEqual(trusted_result_issue_number(event), 2960)

    def test_untrusted_or_pull_request_comments_are_ignored(self):
        untrusted = {
            "comment": {"user": {"login": "maintainer"}, "body": "gateway-result:v1"},
            "issue": {"number": 2960},
        }
        pull_request = {
            "comment": {"user": {"login": "github-actions[bot]"}, "body": "gateway-result:v1"},
            "issue": {"number": 2960, "pull_request": {"url": "https://api.github.com/..."}},
        }
        self.assertIsNone(trusted_result_issue_number(untrusted))
        self.assertIsNone(trusted_result_issue_number(pull_request))

    def test_unsupported_event_does_not_run_reconciliation(self):
        with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "push"}, clear=True), patch(
            "scripts.reconcile_gateway_manual_review.queue_main"
        ) as queue:
            self.assertEqual(main(), 0)
            queue.assert_not_called()


if __name__ == "__main__":
    unittest.main()
