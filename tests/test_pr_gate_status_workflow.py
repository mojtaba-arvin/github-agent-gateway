from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/policy.yml").read_text(encoding="utf-8")


class PrGateStatusWorkflowTests(unittest.TestCase):
    def test_required_pr_gate_status_uses_github_actions_integration(self):
        job = WORKFLOW.split("  publish-pr-gate-status:", 1)[1]
        self.assertIn("permissions:\n      statuses: write", job)
        self.assertIn("GH_TOKEN: ${{ github.token }}", job)
        self.assertIn('HEAD_SHA: ${{ github.event.pull_request.head.sha }}', job)
        self.assertIn('GATE_RESULT: ${{ needs.pr-gate.result }}', job)
        self.assertIn('context="PR gate"', job)
        self.assertNotIn("create-github-app-token", job)
        self.assertNotIn("GATEWAY_APP_ID", job)


if __name__ == "__main__":
    unittest.main()
