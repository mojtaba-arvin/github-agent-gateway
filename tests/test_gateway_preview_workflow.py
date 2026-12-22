from pathlib import Path
import re
import unittest


class GatewayPreviewWorkflowTests(unittest.TestCase):
    def test_rejected_request_can_be_corrected_and_resubmitted_by_original_actor(self):
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/gateway-inbox-preview.yml"
        content = workflow.read_text(encoding="utf-8")
        self.assertIn("issue_comment:", content)
        self.assertIn("types: [created]", content)
        self.assertIn("github.event.comment.body == '/gateway retry'", content)
        self.assertIn("github.event.comment.user.id == github.event.issue.user.id", content)
        self.assertIn("state=open", content)
        self.assertIn("Correct the request body", content)

    def test_preview_admission_concurrency_is_scoped_per_issue(self):
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/gateway-inbox-preview.yml"
        content = workflow.read_text(encoding="utf-8")
        self.assertIn("group: gateway-inbox-admission-${{ github.event.issue.number }}-${{ github.event_name }}", content)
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
        self.assertIn("actions: write", wake)
        self.assertIn("contents: read", wake)
        self.assertIn("issues: write", wake)
        self.assertIn("issue_number: ${{ github.event.issue.number }}", preview)
        self.assertIn("rate_limit_deferred", wake)
        self.assertIn("Publish sanitized rate-limit retry metadata to source Issue", wake)
        self.assertIn("python scripts/recover_stale_queue_runs.py", wake)
        self.assertIn("if: steps.queue-state.outputs.dispatch_required == 'true'", wake)
        self.assertNotIn("count_runs queued", wake)
        self.assertIn('cron: "2-59/5 * * * *"', queue)
        self.assertIn("cancel-in-progress: false", queue)

    def test_queue_actions_inventory_uses_single_repository_read_only_app_token(self):
        root = Path(__file__).resolve().parents[1]
        queue = (root / ".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        self.assertIn("id: actions-read-token", queue)
        self.assertIn("permission-metadata: read", queue)
        self.assertIn("permission-actions: read", queue)
        self.assertIn("GATEWAY_ACTIONS_READ_TOKEN: ${{ steps.actions-read-token.outputs.token }}", queue)
        self.assertIn("GH_TOKEN: ${{ github.token }}", queue)
        self.assertIn("repositories: ${{ github.event.repository.name }}", queue)

    def test_preview_recovery_uses_a_separate_actions_read_token(self):
        root = Path(__file__).resolve().parents[1]
        preview = (root / ".github/workflows/gateway-inbox-preview.yml").read_text(encoding="utf-8")
        wake = preview.split("  wake_queue:", 1)[1]
        self.assertIn("id: actions-read-token", wake)
        self.assertIn("permission-actions: read", wake)
        self.assertIn("GATEWAY_ACTIONS_READ_TOKEN: ${{ steps.actions-read-token.outputs.token }}", wake)
        self.assertIn("GH_TOKEN: ${{ steps.gateway-app-token.outputs.token }}", wake)

    def test_stale_queue_recovery_is_bounded_and_validates_filtered_pagination(self):
        root = Path(__file__).resolve().parents[1]
        script = (root / "scripts/recover_stale_queue_runs.py").read_text(encoding="utf-8")
        queue = (root / "scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn("STALE_QUEUED_RUN_AGE_SECONDS", script)
        self.assertIn("cancel_stale_queue_worker", script)
        self.assertIn("/force-cancel", script)
        self.assertIn('queue.api(token, "DELETE"', script)
        self.assertIn("deleted_run_ids", script)
        self.assertIn("read_zero_jobs", script)
        self.assertIn('".github/workflows/gateway-inbox-queue.yml"', script)
        self.assertIn("dispatch_required", script)
        self.assertIn("total != expected_total", script)
        self.assertIn("len(runs) < WORKFLOW_RUN_PAGE_SIZE", script)
        self.assertIn("MAX_WORKFLOW_RUN_PAGES", script)
        self.assertIn("workflow run inventory exceeded the pagination limit", script)
        self.assertIn('if jobs:', queue)
        self.assertIn('latest.get("conclusion")=="cancelled"', queue)
        self.assertIn("cancel_stale:bool=False", queue)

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
        self.assertIn('cron: "2-59/5 * * * *"', queue)
        self.assertIn("QUEUE_SCAN_MODE: ${{ github.event.schedule == '13,43 * * * *' && 'orphan_reconcile' || inputs.scan_mode || 'active_queue' }}", queue)

    def test_preview_requires_protocol_marker_at_the_start_of_the_issue_body(self):
        root = Path(__file__).resolve().parents[1]
        preview = (root / ".github/workflows/gateway-inbox-preview.yml").read_text(encoding="utf-8")
        self.assertIn("startsWith(github.event.issue.body || '', 'gateway-request:v1')", preview)
        self.assertNotIn("contains(github.event.issue.body || '', 'gateway-request:v1')", preview)
        self.assertIn('if not body.startswith("gateway-request:v1\\\\n"):', preview)

    def test_pending_work_index_skips_gateway_request_transport_issues(self):
        root = Path(__file__).resolve().parents[1]
        pending = (root / ".github/workflows/pending-actions.yml").read_text(encoding="utf-8")
        self.assertIn("!startsWith(github.event.issue.body || '', 'gateway-request:v1')", pending)
