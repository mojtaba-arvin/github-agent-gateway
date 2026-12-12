from __future__ import annotations

import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class OpenStrategistPortfolioWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.workflow = (ROOT / ".github/workflows/openstrategist-owner-portfolio-discovery.yml").read_text(encoding="utf-8")
        self.script = (ROOT / "scripts/openstrategist_portfolio_discovery.py").read_text(encoding="utf-8")
        self.config = json.loads((ROOT / ".github/openstrategist-portfolio.json").read_text(encoding="utf-8"))

    def test_schedule_uses_protected_gateway_and_exact_public_consumer(self):
        self.assertIn("schedule:", self.workflow)
        self.assertIn("workflow_dispatch:", self.workflow)
        self.assertIn("gateway_request_id:", self.workflow)
        self.assertIn("run-name: OpenStrategist portfolio discovery / ${{ inputs.gateway_request_id }}", self.workflow)
        config = self.workflow.split("Validate protected OpenStrategist owner and destination configuration",1)[1].split("Check out the public OpenStrategist processor source",1)[0]
        self.assertIn("GATEWAY_REQUEST_ID: ${{ inputs.gateway_request_id }}", config)
        self.assertIn("EVENT_NAME: ${{ github.event_name }}", config)
        self.assertIn("Gateway-generated correlation ID", self.workflow)
        self.assertIn("repository: ${{ steps.config.outputs.destination_repository }}", self.workflow)
        self.assertIn("ref: main", self.workflow)
        self.assertEqual(self.config["target"]["repository"], "mojtaba-arvin/openstrategist")
        self.assertEqual(self.config["target"]["repository_id"], 1484734686)

    def test_discovery_and_destination_tokens_are_separate_and_minimal(self):
        inventory = self.workflow.split("Mint installation-wide metadata-read token for portfolio discovery only",1)[1].split("Mint exact OpenStrategist destination PR token",1)[0]
        self.assertIn("permission-metadata: read", inventory)
        self.assertNotIn("repositories:", inventory)
        self.assertNotIn("permission-contents:", inventory)
        destination = self.workflow.split("Mint exact OpenStrategist destination PR token",1)[1].split("Verify both tokens",1)[0]
        self.assertIn("repositories: ${{ steps.config.outputs.destination_repository_name }}", destination)
        self.assertIn("permission-contents: write", destination)
        self.assertIn("permission-pull-requests: write", destination)
        self.assertIn("permission-checks: read", destination)
        self.assertIn("GATEWAY_INSTALLATION_ID", self.workflow)

    def test_discovery_receives_short_lived_app_jwt_for_installation_permission_audit(self):
        jwt_step = self.workflow.split("Mint short-lived Gateway App JWT for installation permission audit",1)[1].split("Discover, sanitize, reconcile, and validate the public owner inventory",1)[0]
        self.assertIn("GATEWAY_APP_ID: ${{ vars.GATEWAY_APP_ID }}", jwt_step)
        self.assertIn("GATEWAY_APP_PRIVATE_KEY: ${{ secrets.GATEWAY_APP_PRIVATE_KEY }}", jwt_step)
        self.assertIn('crypto.sign("RSA-SHA256"', jwt_step)
        self.assertIn("exp: now + 540", jwt_step)
        self.assertIn("iat: now - 60", jwt_step)
        self.assertIn("::add-mask::", jwt_step)
        discovery = self.workflow.split("Discover, sanitize, reconcile, and validate the public owner inventory",1)[1].split("Create or update the normal destination pull request",1)[0]
        self.assertIn("GATEWAY_APP_JWT: ${{ steps.app-jwt.outputs.jwt }}", discovery)

    def test_processor_runs_only_sanitized_snapshot_and_never_uploads_it(self):
        self.assertIn("sys.path.insert(0, str(ROOT))", self.script)
        self.assertIn("rest.installation.repositories.list", self.script)
        self.assertIn("item.get(\"visibility\") != \"public\"", self.script)
        self.assertIn("item.get(\"private\") is not False", self.script)
        self.assertIn("manifest_path.write_text", self.script)
        self.assertIn("observation_path.write_text", self.script)
        self.assertNotIn("upload-artifact", self.workflow)

    def test_delivery_is_pr_only_and_readback_is_exact(self):
        self.assertIn("git push --set-upstream origin \"$BRANCH\"", self.workflow)
        self.assertIn("gh pr create", self.workflow)
        self.assertIn('gh api "repos/$DESTINATION_REPOSITORY/commits/$REMOTE_SHA/check-runs?per_page=100"', self.workflow)
        self.assertIn('select(.name == "policy-gate")', self.workflow)
        self.assertNotIn('select(.name == "PR gate")', self.workflow)
        self.assertIn('test "$PR_HEAD_SHA" = "$REMOTE_SHA"', self.workflow)
        self.assertIn('test "$FINAL_REMOTE_SHA" = "$REMOTE_SHA"', self.workflow)
        self.assertIn('if [[ "$GATE_CONCLUSION" != "success" ]]', self.workflow)
        self.assertIn("seq 1 60", self.workflow)
        self.assertIn("sleep 10", self.workflow)
        self.assertNotIn('gh pr checks "$PR_URL" --watch --fail-fast', self.workflow)
        self.assertIn('test "$LOCAL_SHA" = "$REMOTE_SHA"', self.workflow)
        self.assertIn('git rev-parse "FETCH_HEAD:$path"', self.workflow)
        self.assertNotIn("gh pr merge", self.workflow)
        self.assertNotIn("git push origin main", self.workflow)

    def test_discovery_failures_never_echo_raw_api_error_bodies(self):
        self.assertIn('print(f"PORTFOLIO_DISCOVERY_FAILED: {type(exc).__name__}"', self.script)
        self.assertNotIn("str(exc)", self.script)


if __name__ == "__main__":
    unittest.main()
