from __future__ import annotations

from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class MetadataWorkflowSecurityTests(unittest.TestCase):
    def setUp(self):
        self.workflow = (ROOT / "templates/metadata-admin.yml").read_text(encoding="utf-8")

    def test_metadata_workflow_is_separate_and_pr_excluded(self):
        self.assertIn("agent-metadata:v1", self.workflow)
        self.assertIn("github.event.issue.pull_request == null", self.workflow)
        self.assertIn("metadata-admin", self.workflow)
        self.assertNotIn("contents: write", self.workflow)

    def test_privileged_secret_and_token_are_after_environment_gate(self):
        self.assertIn("environment:\n      name: metadata-admin", self.workflow)
        sentinel = self.workflow.index("METADATA_ADMIN_GATE_SENTINEL")
        token = self.workflow.index("Mint one-repository metadata App token")
        apply = self.workflow.index("Apply only the fixed Description and Topics endpoints")
        self.assertLess(sentinel, token)
        self.assertLess(token, apply)
        self.assertIn("permission-administration: write", self.workflow)
        self.assertGreater(self.workflow.index("secrets."), self.workflow.index("environment:"))
        self.assertIn("METADATA_ADMIN_APP_PRIVATE_KEY", self.workflow)
        self.assertIn("actions/create-github-app-token@f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc", self.workflow)

    def test_only_two_fixed_metadata_write_routes_exist(self):
        self.assertIn('gh api --method PATCH "repos/$GITHUB_REPOSITORY"', self.workflow)
        self.assertIn('gh api --method PUT "repos/$GITHUB_REPOSITORY/topics"', self.workflow)
        self.assertEqual(self.workflow.count("gh api --method PATCH"), 1)
        self.assertEqual(self.workflow.count("gh api --method PUT"), 1)
        self.assertNotIn("curl ", self.workflow)
        self.assertNotIn("graphql", self.workflow.lower())

    def test_preview_digest_is_revalidated_and_readback_is_required(self):
        self.assertIn("GATEWAY_EXPECTED_DIGEST", self.workflow)
        self.assertIn("request body changed after preview", self.workflow)
        self.assertIn("metadata_cli apply-payload", self.workflow)
        self.assertIn("metadata_cli verify", self.workflow)
        self.assertIn("gateway-metadata-audit:v1", self.workflow)
        self.assertIn("Reject a previously completed request ID", self.workflow)

    def test_every_checkout_disables_persisted_credentials(self):
        self.assertEqual(self.workflow.count("persist-credentials: false"), 4)


if __name__ == "__main__":
    unittest.main()
