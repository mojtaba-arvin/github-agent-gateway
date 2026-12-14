from pathlib import Path
import re
import unittest


class GatewayPreviewWorkflowTests(unittest.TestCase):
    def test_preview_admission_concurrency_is_scoped_per_issue(self):
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/gateway-inbox-preview.yml"
        content = workflow.read_text(encoding="utf-8")
        self.assertIn("group: gateway-inbox-admission-${{ github.event.issue.number }}", content)
        self.assertIn("cancel-in-progress: false", content)

    def test_durable_queue_wakeup_is_serialized_and_checks_exact_workflow_state(self):
        root = Path(__file__).resolve().parents[1]
        preview = (root / ".github/workflows/gateway-inbox-preview.yml").read_text(encoding="utf-8")
        queue = (root / ".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        self.assertIn("queued: ${{ steps.enqueue.outputs.queued }}", preview)
        self.assertIn('echo "queued=true" >> "$GITHUB_OUTPUT"', preview)
        enqueue = preview.split("Persist the validated request in the shared durable Apply queue", 1)[1].split(
            "Redact a private or unverified request", 1
        )[0]
        self.assertNotIn("actions/workflows/gateway-inbox-queue.yml/dispatches", enqueue)
        self.assertIn("gateway-queue:v1", enqueue)
        wake = preview.split("  wake_queue:", 1)[1]
        self.assertIn("group: gateway-inbox-queue-wakeup", wake)
        self.assertIn("cancel-in-progress: false", wake)
        self.assertIn("count_runs queued", wake)
        self.assertIn("count_runs in_progress", wake)
        self.assertIn("if: steps.queue-state.outputs.dispatch_required == 'true'", wake)
        self.assertIn("if ! queued_count=", wake)
        self.assertIn("if ! running_count=", wake)
        self.assertIn("skipping wake-up", wake)
        self.assertIn("scheduled scanner remains the recovery path", wake)
        self.assertIn('cron: "*/5 * * * *"', queue)
        self.assertIn("cancel-in-progress: false", queue)

    def test_queue_wakeup_coalescing_cannot_drop_durable_requests(self):
        root = Path(__file__).resolve().parents[1]
        preview = (root / ".github/workflows/gateway-inbox-preview.yml").read_text(encoding="utf-8")
        queue = (root / ".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        enqueue = preview.split("Persist the validated request in the shared durable Apply queue", 1)[1].split(
            "Redact a private or unverified request", 1
        )[0]
        self.assertLess(enqueue.index('gh api --method POST "repos/$GITHUB_REPOSITORY/issues/$ISSUE_NUMBER/comments"'),
                        enqueue.index('echo "queued=true" >> "$GITHUB_OUTPUT"'))
        self.assertIn("group: gateway-inbox-queue-wakeup", preview)
        self.assertIn('cron: "*/5 * * * *"', queue)
        self.assertIn("QUEUE_SCAN_MODE: ${{ github.event.schedule == '13,43 * * * *' && 'orphan_reconcile' || inputs.scan_mode || 'active_queue' }}", queue)

