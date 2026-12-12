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
        self.assertIn("hasNextPage",step)
        self.assertIn("scripts/check_duplicate_request.py",step)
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

    def test_duplicate_and_terminal_replay_guards_remain_mandatory(self):
        root=Path(__file__).resolve().parents[1]
        workflow=(root/".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        self.assertIn("scripts/check_duplicate_request.py",workflow)
        helper=(root/"scripts/check_duplicate_request.py").read_text(encoding="utf-8")
        self.assertIn("DUPLICATE_REQUEST_ID",helper)
        self.assertIn("This request already has a terminal result.",helper)
        self.assertIn("DUPLICATE_IDEMPOTENCY_KEY",helper)
        self.assertIn("DUPLICATE_VALIDATION_LIMIT_EXCEEDED",helper)


if __name__ == "__main__":
    unittest.main()
