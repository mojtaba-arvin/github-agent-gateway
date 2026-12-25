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
        self.assertIn("monotonic_ms()",step)
        self.assertNotIn("date +%s%3N",step)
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
        self.assertIn("monotonic_ms()",step)
        self.assertNotIn("date +%s%3N",step)
        self.assertIn("requestMatches:search",step)
        self.assertIn("idempotencyMatches:search",step)
        self.assertIn("scripts/check_duplicate_request.py",step)
        self.assertNotIn("gh api graphql --paginate",step)
        self.assertIn("comments?per_page=51&sort=created&direction=desc",step)
        self.assertIn("createdAt: .created_at",step)
        self.assertIn("pageInfo: {hasPreviousPage: (($predecessor_comments[0] | length) > 50), hasNextPage: false}",step)
        self.assertNotIn("issues?state=all",step)
        self.assertIn("group: gateway-inbox-admission",workflow)

    def test_workflow_dispatch_duplicate_search_uses_exact_admission_marker(self):
        root = Path(__file__).resolve().parents[1]
        for relative in (
            ".github/workflows/gateway-inbox-preview.yml",
            ".github/workflows/gateway-inbox-apply.yml",
        ):
            workflow = (root / relative).read_text(encoding="utf-8")
            self.assertIn(
                'IDEMPOTENCY_QUERY="repo:${GITHUB_REPOSITORY} is:issue in:comments \\"${IDEMPOTENCY_KEY}\\""',
                workflow,
            )
            self.assertNotIn(
                'IDEMPOTENCY_QUERY="repo:${GITHUB_REPOSITORY} is:issue in:body \\"${TARGET_REPOSITORY}\\" \\"${WORKFLOW}\\" \\"${TARGET_REF}\\""',
                workflow,
            )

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
            self.assertIn("monotonic_ms()", step)
            self.assertNotIn("date +%s%3N", step)
            self.assertIn("GITHUB_STEP_SUMMARY", step)
            self.assertIn("first:50", step)
            self.assertIn("comments(last:50)", step)


    def test_workflow_dispatch_idempotency_search_scans_bounded_gateway_request_inventory(self):
        root=Path(__file__).resolve().parents[1]
        for path, start_marker, end_marker in (
            (".github/workflows/gateway-inbox-apply.yml", "Reject duplicate request IDs and completed replays", "Mint a Gateway-repository App token"),
            (".github/workflows/gateway-inbox-preview.yml", "Reject duplicate request IDs before queue admission", "Persist the validated request in the shared durable Apply queue"),
        ):
            workflow=(root/path).read_text(encoding="utf-8")
            start=workflow.index(start_marker)
            end=workflow.index(end_marker,start)
            step=workflow[start:end]
            self.assertIn('"workflow.dispatch"', step)
            self.assertIn('elif [[ "$OPERATION" == "workflow.dispatch" ]]; then', step)
            self.assertIn(r'IDEMPOTENCY_QUERY="repo:${GITHUB_REPOSITORY} is:issue in:body \"${TARGET_REPOSITORY}\" \"${WORKFLOW}\" \"${TARGET_REF}\"', step)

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

    def test_preview_duplicate_validation_usage_artifact_is_schema_v4_and_sanitized(self):
        import json
        import tempfile
        from pathlib import Path
        from scripts.check_duplicate_request import write_duplicate_validation_usage

        response = {"data": {"rateLimit": {"cost": 2, "remaining": 4780, "resetAt": "2026-12-23T16:01:19Z"}}}
        metrics = {"graphql_cost": 2, "idempotency_searches": 1}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "usage.json"
            self.assertTrue(write_duplicate_validation_usage(response, metrics, 123, path))
            artifact = json.loads(path.read_text())
        self.assertEqual(artifact["schema_version"], 4)
        self.assertEqual(artifact["operation"], "gateway.inbox.preview.duplicate_validation")
        self.assertEqual(artifact["operation_variant"], "duplicate_validation_with_idempotency")
        self.assertEqual(artifact["request_count"], 1)
        self.assertEqual(artifact["elapsed_ms"], 123)
        self.assertEqual(artifact["groups"][0]["credential_kind"], "job_token")
        self.assertEqual(artifact["groups"][0]["resource_class"], "graphql_points")
        self.assertEqual(artifact["groups"][0]["rate_limit_cost"], 2)
        self.assertEqual(artifact["rate_limits"][0]["remaining_units"], 4780)
        serialized = json.dumps(artifact)
        for secret in ("owner/repo", "issue-123", "secret-token", "idempotency-key", "raw-query"):
            self.assertNotIn(secret, serialized)

    def test_preview_workflow_uploads_only_scoped_duplicate_validation_artifact(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/gateway-inbox-preview.yml").read_text()
        self.assertIn("GRAPHQL_REQUEST_STARTED_MS", workflow)
        self.assertIn("GRAPHQL_REQUEST_ELAPSED_MS", workflow)
        self.assertIn("monotonic_ms()", workflow)
        self.assertNotIn("date +%s%3N", workflow)
        self.assertIn("--usage-file gateway-preview-duplicate-validation-api-usage.json", workflow)
        self.assertIn("gateway-preview-duplicate-validation-api-usage-${{ github.run_id }}", workflow)
        self.assertIn("steps.duplicate-validation.outcome == 'success'", workflow)
        self.assertIn("retention-days: 7", workflow)



    def test_preview_duplicate_validation_request_only_variant_and_malformed_response(self):
        import json
        import tempfile
        from pathlib import Path
        from scripts.check_duplicate_request import write_duplicate_validation_usage

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "usage.json"
            response = {"data": {"rateLimit": {"cost": 1, "remaining": 4900, "resetAt": "2026-12-23T16:01:19Z"}}}
            self.assertTrue(write_duplicate_validation_usage(response, {"graphql_cost": 1, "idempotency_searches": 0}, 80, path))
            artifact = json.loads(path.read_text())
        self.assertEqual(artifact["operation_variant"], "duplicate_validation_request_only")
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                write_duplicate_validation_usage({"data": {}}, {"graphql_cost": 1}, 80, Path(directory) / "bad.json")

    def test_preview_duplicate_validation_rejects_negative_elapsed_sample(self):
        import tempfile
        from pathlib import Path
        from scripts.check_duplicate_request import write_duplicate_validation_usage

        response = {"data": {"rateLimit": {"cost": 1, "remaining": 4900, "resetAt": "2026-12-23T16:01:19Z"}}}
        metrics = {"graphql_cost": 1, "idempotency_searches": 0}
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "non-negative integer"):
                write_duplicate_validation_usage(response, metrics, -1, Path(directory) / "usage.json")


if __name__ == "__main__":
    unittest.main()
