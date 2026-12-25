from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/policy.yml").read_text(encoding="utf-8")


class PrGateStatusWorkflowTests(unittest.TestCase):
    def test_required_pr_gate_status_uses_scoped_gateway_app_token(self):
        job = WORKFLOW.split("  publish-pr-gate-status:", 1)[1]
        self.assertIn("uses: actions/create-github-app-token@f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc", job)
        self.assertIn("client-id: ${{ vars.GATEWAY_APP_ID }}", job)
        self.assertIn("private-key: ${{ secrets.GATEWAY_APP_PRIVATE_KEY }}", job)
        self.assertIn("repositories: github-agent-gateway", job)
        self.assertIn("permission-statuses: write", job)
        self.assertIn("GH_TOKEN: ${{ steps.gateway-token.outputs.token }}", job)
        self.assertNotIn("GH_TOKEN: ${{ github.token }}", job)
        self.assertIn('context="PR gate"', job)


if __name__ == "__main__":
    unittest.main()
