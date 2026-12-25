"""Regression tests for Gateway Issue Inbox admission serialization."""
from pathlib import Path
import unittest


class InboxAdmissionConcurrencyTests(unittest.TestCase):
    def test_issue_open_and_retry_events_share_one_per_issue_lock(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/gateway-inbox-preview.yml").read_text(encoding="utf-8")
        self.assertIn("  issues:\n    types: [opened]", workflow)
        self.assertIn("  issue_comment:\n    types: [created]", workflow)
        self.assertIn(
            "group: gateway-inbox-admission-${{ inputs.issue_number || github.event.issue.number }}",
            workflow,
        )
        self.assertNotIn(
            "group: gateway-inbox-admission-${{ inputs.issue_number || github.event.issue.number }}-${{ github.event_name }}",
            workflow,
        )
        self.assertIn("cancel-in-progress: false", workflow)

    def test_retry_restoration_keeps_original_preview_identity(self):
        from scripts.process_gateway_queue import restore_retry_admission_record

        identity = {
            "request_id": "same-issue-request",
            "request_digest": "a" * 64,
            "actor_id": "6056661",
            "repository": "mojtaba-arvin/github-agent-gateway",
            "idempotency_key": "",
            "operation": "workflow.dispatch",
        }
        original = {
            **identity,
            "status": "queued",
            "dispatch_authorized": True,
            "attempt": 0,
            "queue_reason": "initial_admission",
            "retry_at": "2026-12-23T17:00:00Z",
            "gateway_sha": "b" * 40,
            "preview_run": "https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/100",
        }
        result = restore_retry_admission_record(
            [({"id": 1}, original)],
            identity,
            "https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/101",
            "c" * 40,
            "2026-12-23T17:01:00Z",
            [],
            "mojtaba-arvin/github-agent-gateway",
        )
        self.assertEqual(result["preview_run"], original["preview_run"])
        self.assertEqual(
            result["retry_preview_run"],
            "https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/101",
        )


if __name__ == "__main__":
    unittest.main()
