from pathlib import Path
import unittest


class DuplicateValidationMetricsTests(unittest.TestCase):
    def test_apply_duplicate_validation_uses_bounded_graphql_search(self):
        root=Path(__file__).resolve().parents[1]
        workflow=(root/".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        start=workflow.index("Reject duplicate request IDs and completed replays")
        end=workflow.index("Mint a Gateway-repository App token for Inbox control-plane operations",start)
        step=workflow[start:end]
        self.assertIn("DUPLICATE_VALIDATION_STARTED_MS",step)
        self.assertIn("DUPLICATE_VALIDATION_ELAPSED_MS",step)
        self.assertIn("gh api graphql",step)
        self.assertIn("requestMatches:search",step)
        self.assertIn("idempotencyMatches:search",step)
        self.assertIn("issueCount",step)
        self.assertIn("hasPreviousPage",step)
        self.assertIn("first:50",step)
        self.assertIn("comments(last:50)",step)
        self.assertIn("rateLimit{cost remaining resetAt}",step)
        self.assertNotIn("first:100",step)
        self.assertNotIn("comments(first:100)",step)
        self.assertIn("scripts/check_duplicate_request.py",step)
        self.assertIn("hasPreviousPage",step)
        self.assertIn("first:50",step)
        self.assertIn("comments(last:50)",step)
        self.assertIn("rateLimit{cost remaining resetAt}",step)
        self.assertNotIn("first:100",step)
        self.assertNotIn("--paginate",step)
        self.assertNotIn("issues?state=all",step)

    def test_preview_duplicate_validation_uses_bounded_graphql_search(self):
        root=Path(__file__).resolve().parents[1]
        workflow=(root/".github/workflows/gateway-inbox-preview.yml").read_text(encoding="utf-8")
        start=workflow.index("Reject duplicate request IDs before queue admission")
        end=workflow.index("Persist the validated request in the shared durable Apply queue",start)
        step=workflow[start:end]
        self.assertIn("gh api graphql",step)
        self.assertIn("requestMatches:search",step)
        self.assertIn("idempotencyMatches:search",step)
        self.assertIn("scripts/check_duplicate_request.py",step)
        self.assertNotIn("--paginate",step)
        self.assertNotIn("issues?state=all",step)
        self.assertIn("group: gateway-inbox-admission",workflow)

    def test_duplicate_validator_exports_graphql_cost_and_summary_metrics(self):
        root=Path(__file__).resolve().parents[1]
        helper=(root/"scripts/check_duplicate_request.py").read_text(encoding="utf-8")
        self.assertIn('"graphql_cost"', helper)
        self.assertIn('"graphql_remaining"', helper)
        self.assertIn('"graphql_reset_at"', helper)
        self.assertIn("GITHUB_STEP_SUMMARY", helper)
        self.assertIn("GITHUB_OUTPUT", helper)
        self.assertIn("hasPreviousPage", helper)
        self.assertIn("count > 50", helper)

    def test_duplicate_and_terminal_replay_guards_remain_mandatory(self):
        root=Path(__file__).resolve().parents[1]
        workflow=(root/".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        self.assertIn("scripts/check_duplicate_request.py",workflow)
        helper=(root/"scripts/check_duplicate_request.py").read_text(encoding="utf-8")
        self.assertIn("DUPLICATE_REQUEST_ID",helper)
        self.assertIn("This request already has a terminal result.",helper)
        self.assertIn("DUPLICATE_IDEMPOTENCY_KEY",helper)
        self.assertIn("DUPLICATE_VALIDATION_LIMIT_EXCEEDED",helper)


    def test_irrelevant_idempotency_search_is_skipped_and_timing_is_summarized(self):
        root=Path(__file__).resolve().parents[1]
        for path, start_marker, end_marker in (
            (".github/workflows/gateway-inbox-apply.yml", "Reject duplicate request IDs and completed replays", "Mint a Gateway-repository App token"),
            (".github/workflows/gateway-inbox-preview.yml", "Reject duplicate request IDs before queue admission", "Persist the validated request in the shared durable Apply queue"),
        ):
            workflow=(root/path).read_text(encoding="utf-8")
            start=workflow.index(start_marker)
            end=workflow.index(end_marker,start)
            step=workflow[start:end]
            self.assertIn('if [[ -n "$IDEMPOTENCY_KEY"', step)
            self.assertIn("INCLUDE_IDEMPOTENCY=false", step)
            self.assertIn("INCLUDE_IDEMPOTENCY=true", step)
            self.assertIn("@include(if:$includeIdempotency)", step)
            self.assertIn('includeIdempotency="$INCLUDE_IDEMPOTENCY"', step)
            self.assertIn("idempotencyMatches:search", step)
            self.assertIn("DUPLICATE_VALIDATION_ELAPSED_MS", step)
            self.assertIn("GITHUB_STEP_SUMMARY", step)
            self.assertIn("first:50", step)
            self.assertIn("comments(last:50)", step)


    def test_preview_and_queue_admission_have_bounded_concurrency(self):
        root=Path(__file__).resolve().parents[1]
        preview=(root/".github/workflows/gateway-inbox-preview.yml").read_text(encoding="utf-8")
        queue=(root/".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        self.assertIn("group: gateway-inbox-admission-", preview)
        self.assertIn("cancel-in-progress: false", preview)
        self.assertIn("gateway-inbox-state-reconciliation", queue)
        self.assertIn("gateway-inbox-manual-review-state-reconciliation", queue)
        self.assertIn("cancel-in-progress: false", queue)

    def test_search_metrics_distinguish_one_request_from_conditional_search_fields(self):
        root=Path(__file__).resolve().parents[1]
        helper=(root/"scripts/check_duplicate_request.py").read_text(encoding="utf-8")
        self.assertIn('"graphql_requests": 1', helper)
        self.assertIn('"graphql_searches": 1 + int(requires_idempotency_search)', helper)
        self.assertIn('"idempotency_searches": int(requires_idempotency_search)', helper)
if __name__ == "__main__":
    unittest.main()
