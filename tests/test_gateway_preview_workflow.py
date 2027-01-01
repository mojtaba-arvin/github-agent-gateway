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

    def test_rejected_retry_preserves_existing_queue_lifecycle(self):
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/gateway-inbox-preview.yml"
        content = workflow.read_text(encoding="utf-8")
        enqueue = content.split("Persist the validated request in the shared durable Apply queue", 1)[1].split(
            "Redact a private or unverified request", 1
        )[0]
        self.assertIn("RetryAdmissionNotAuthorized", enqueue)
        self.assertIn("except RetryAdmissionNotAuthorized:", enqueue)
        self.assertIn("retry_not_admitted=true", enqueue)
        self.assertIn("No queue marker, lease, Issue state, or labels were changed.", enqueue)
        self.assertNotIn("state=closed", enqueue)
        self.assertNotIn("gateway-result-unconfirmed", enqueue)
        reconcile = content.split("Reconcile request labels to the canonical taxonomy", 1)[1].split(
            "Redact a private or unverified request", 1
        )[0]
        self.assertIn("if: steps.enqueue.outputs.queued == 'true'", reconcile)
        dispatch = content.split("Dispatch durable Apply queue scan directly from the admitted preview run", 1)[1]
        self.assertIn("if: steps.enqueue.outputs.queued == 'true'", dispatch)
        rejection = content.split("Report rejected request without echoing its contents", 1)[1].split(
            "Dispatch durable Apply queue scan directly from the admitted preview run", 1
        )[0]
        self.assertIn("steps.enqueue.outputs.retry_not_admitted != 'true'", rejection)

    def test_preview_and_apply_duplicate_validation_timing_uses_monotonic_clock(self):
        root = Path(__file__).resolve().parents[1]
        for workflow_name in ("gateway-inbox-preview.yml", "gateway-inbox-apply.yml"):
            source = (root / ".github" / "workflows" / workflow_name).read_text(encoding="utf-8")
            self.assertIn("monotonic_ms() {", source)
            self.assertIn("time.monotonic_ns() // 1_000_000", source)
            self.assertIn('DUPLICATE_VALIDATION_STARTED_MS="$(monotonic_ms)"', source)
            self.assertIn("DUPLICATE_VALIDATION_ELAPSED_MS=$(( $(monotonic_ms) - DUPLICATE_VALIDATION_STARTED_MS ))", source)

    def test_preview_and_apply_search_exact_dispatch_admission_markers(self):
        root = Path(__file__).resolve().parents[1]
        preview = (root / ".github/workflows/gateway-inbox-preview.yml").read_text(encoding="utf-8")
        apply = (root / ".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        expected_query = 'IDEMPOTENCY_QUERY="repo:${GITHUB_REPOSITORY} is:issue in:comments \\\"${IDEMPOTENCY_KEY}\\\""'
        self.assertIn('elif [[ "$OPERATION" == "workflow.dispatch" ]]; then', preview)
        self.assertIn('elif [[ "$OPERATION" == "workflow.dispatch" ]]; then', apply)
        self.assertIn(expected_query, preview)
        self.assertIn(expected_query, apply)
        preview_duplicate_step = preview.split("      - name: Reject duplicate request IDs before queue admission", 1)[1].split(
            "      - name:", 1
        )[0]
        self.assertIn("GH_REPO: ${{ github.repository }}", preview_duplicate_step)
        self.assertIn('-f requestQuery="$REQUEST_QUERY"', preview_duplicate_step)
        self.assertIn('-f idempotencyQuery="$IDEMPOTENCY_QUERY"', preview_duplicate_step)
        self.assertNotIn('-F idempotencyQuery="$IDEMPOTENCY_QUERY"', preview_duplicate_step)
        apply_duplicate_step = apply.split("      - name: Reject duplicate request IDs and completed replays", 1)[1].split(
            "      - name:", 1
        )[0]
        self.assertIn("GH_REPO: ${{ github.repository }}", apply_duplicate_step)
        self.assertIn('-f requestQuery="$REQUEST_QUERY"', apply_duplicate_step)
        self.assertIn('-f idempotencyQuery="$IDEMPOTENCY_QUERY"', apply_duplicate_step)
        self.assertNotIn('-F idempotencyQuery="$IDEMPOTENCY_QUERY"', apply_duplicate_step)
        duplicate_step = apply.split("      - name: Reject duplicate request IDs and completed replays", 1)[1].split(
            "      - name:", 1
        )[0]
        self.assertIn("TARGET_REPOSITORY: ${{ inputs.repository }}", duplicate_step)
        self.assertIn("WORKFLOW: ${{ steps.validate-request.outputs.workflow }}", duplicate_step)
        self.assertIn("TARGET_REF: ${{ steps.validate-request.outputs.ref }}", duplicate_step)
        self.assertNotIn("inputs.workflow", duplicate_step)
        self.assertNotIn("inputs.ref", duplicate_step)

    def test_preview_admission_concurrency_is_scoped_per_issue(self):
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/gateway-inbox-preview.yml"
        content = workflow.read_text(encoding="utf-8")
        self.assertIn("group: gateway-inbox-admission-${{ inputs.issue_number || github.event.issue.number }}", content)
        self.assertNotIn("group: gateway-inbox-admission-${{ inputs.issue_number || github.event.issue.number }}-${{ github.event_name }}", content)
        self.assertIn("cancel-in-progress: false", content)

    def test_exact_issue_recovery_reuses_normal_preview_and_original_actor_identity(self):
        root = Path(__file__).resolve().parents[1]
        preview = (root / ".github/workflows/gateway-inbox-preview.yml").read_text(encoding="utf-8")
        recovery = (root / ".github/workflows/gateway-inbox-recovery.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", preview)
        self.assertIn("issue_number:", preview)
        self.assertIn("inputs.issue_number != ''", preview)
        self.assertIn("steps.extract-request.outputs.actor_id", preview)
        self.assertIn("steps.extract-request.outputs.actor_login", preview)
        self.assertIn("source Issue already has a Preview, admission, diagnosis, or terminal result marker", preview)
        self.assertIn("python scripts/recover_unadmitted_gateway_requests.py", recovery)
        self.assertIn("gateway-preview-recovery:v1", (root / "scripts/recover_unadmitted_gateway_requests.py").read_text(encoding="utf-8"))
        self.assertIn("id: unadmitted", recovery)
        self.assertIn("continue-on-error: true", recovery)
        self.assertIn("Record unadmitted recovery outcome", recovery)
        self.assertIn("steps.unadmitted.outcome", recovery)
        self.assertIn("steps.unadmitted.outputs.inventory_complete", recovery)
        self.assertIn("steps.unadmitted.outputs.search_total", recovery)
        self.assertIn("steps.unadmitted.outputs.scanned", recovery)
        self.assertIn("steps.unadmitted.outputs.search_has_next_page", recovery)
        self.assertIn("steps.unadmitted.outputs.comment_inventory_complete", recovery)
        self.assertIn("more pages: $SEARCH_HAS_NEXT_PAGE", recovery)
        self.assertIn("comment inventory complete: $COMMENT_INVENTORY_COMPLETE", recovery)
        self.assertIn("continue-on-error preserved", recovery)

    def test_durable_queue_wakeup_dispatches_from_the_admission_runner(self):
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
        dispatch = preview.split("Dispatch durable Apply queue scan directly from the admitted preview run", 1)[1]
        self.assertIn("if: steps.enqueue.outputs.queued == 'true'", dispatch)
        self.assertIn("actions/workflows/gateway-inbox-queue.yml/dispatches", dispatch)
        self.assertIn("GH_TOKEN: ${{ github.token }}", dispatch)
        self.assertIn("actions: write", preview)
        self.assertNotIn("  wake_queue:", preview)
        self.assertNotIn("gateway-inbox-queue-wakeup", preview)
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

    def test_preview_wakeup_uses_the_admission_job_token_without_an_extra_runner(self):
        root = Path(__file__).resolve().parents[1]
        preview = (root / ".github/workflows/gateway-inbox-preview.yml").read_text(encoding="utf-8")
        dispatch = preview.split("Dispatch durable Apply queue scan directly from the admitted preview run", 1)[1]
        self.assertIn("GH_TOKEN: ${{ github.token }}", dispatch)
        self.assertIn("if: steps.enqueue.outputs.queued == 'true'", dispatch)
        self.assertNotIn("id: actions-read-token", preview)
        self.assertNotIn("id: gateway-app-token", preview)
        recovery = (root / ".github/workflows/gateway-inbox-recovery.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "*/5 * * * *"', recovery)
        self.assertIn("python scripts/recover_stale_queue_runs.py", recovery)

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

    def test_direct_wakeup_is_after_durable_admission_and_recovery_remains_scheduled(self):
        root = Path(__file__).resolve().parents[1]
        preview = (root / ".github/workflows/gateway-inbox-preview.yml").read_text(encoding="utf-8")
        queue = (root / ".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        recovery = (root / ".github/workflows/gateway-inbox-recovery.yml").read_text(encoding="utf-8")
        enqueue_marker = preview.index('gh api --method POST "repos/$GITHUB_REPOSITORY/issues/$ISSUE_NUMBER/comments"')
        queued_output = preview.index('echo "queued=true" >> "$GITHUB_OUTPUT"')
        dispatch_step = preview.index("Dispatch durable Apply queue scan directly from the admitted preview run")
        self.assertLess(enqueue_marker, queued_output)
        self.assertLess(queued_output, dispatch_step)
        self.assertIn("if: steps.enqueue.outputs.queued == 'true'", preview[dispatch_step:])
        self.assertIn('cron: "2-59/5 * * * *"', queue)
        self.assertIn('cron: "*/5 * * * *"', recovery)
        self.assertIn("group: ${{ (github.event.schedule", queue)
        self.assertNotIn("gateway-inbox-queue-wakeup", preview)

    def test_preview_requires_protocol_marker_at_the_start_of_the_issue_body(self):
        root = Path(__file__).resolve().parents[1]
        preview = (root / ".github/workflows/gateway-inbox-preview.yml").read_text(encoding="utf-8")
        self.assertIn("startsWith(github.event.issue.body || '', 'gateway-request:v1')", preview)
        self.assertNotIn("contains(github.event.issue.body || '', 'gateway-request:v1')", preview)
        self.assertIn(r'if not body.startswith("gateway-request:v1\n"):', preview)

    def test_pending_work_index_skips_gateway_request_transport_issues(self):
        root = Path(__file__).resolve().parents[1]
        pending = (root / ".github/workflows/pending-actions.yml").read_text(encoding="utf-8")
        self.assertIn("!startsWith(github.event.issue.body || '', 'gateway-request:v1')", pending)
