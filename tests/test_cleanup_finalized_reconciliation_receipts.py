import unittest
from pathlib import Path

from scripts.cleanup_finalized_reconciliation_receipts import LABEL, patch_for_issue


class CleanupFinalizedReceiptsTests(unittest.TestCase):
    def test_cleanup_workflow_declares_and_uses_gateway_request_id(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/cleanup-finalized-reconciliation-receipts.yml").read_text()
        self.assertIn("run-name: Gateway finalized receipt cleanup / ${{ inputs.gateway_request_id }}", workflow)
        self.assertIn("      gateway_request_id:", workflow)

    def test_removes_active_label_and_assignees_preserving_other_labels(self):
        issue = {
            "state": "closed",
            "labels": [{"name": LABEL}, {"name": "gateway-result-unconfirmed"}, {"name": "bug"}],
            "assignees": [{"login": "mojtaba-arvin"}],
        }
        self.assertEqual(
            patch_for_issue(issue),
            {"labels": ["gateway-result-unconfirmed", "bug"], "assignees": []},
        )

    def test_patch_does_not_change_closed_state_or_close_reason(self):
        issue = {
            "state": "closed",
            "state_reason": "not_planned",
            "labels": [{"name": LABEL}],
            "assignees": [],
        }
        patch = patch_for_issue(issue)
        self.assertEqual(patch, {"labels": [], "assignees": []})
        self.assertNotIn("state", patch)
        self.assertNotIn("state_reason", patch)

    def test_skips_closed_receipt_without_stale_metadata(self):
        issue = {"state": "closed", "labels": [{"name": "bug"}], "assignees": []}
        self.assertIsNone(patch_for_issue(issue))

    def test_never_mutates_open_issues_or_pull_requests(self):
        self.assertIsNone(patch_for_issue({
            "state": "open", "labels": [{"name": LABEL}],
            "assignees": [{"login": "mojtaba-arvin"}],
        }))
        self.assertIsNone(patch_for_issue({
            "state": "closed", "pull_request": {"url": "https://api.github.com/..."},
            "labels": [{"name": LABEL}], "assignees": [{"login": "mojtaba-arvin"}],
        }))


if __name__ == "__main__":
    unittest.main()
