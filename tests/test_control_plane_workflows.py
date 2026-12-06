from __future__ import annotations
from pathlib import Path
import unittest

ROOT=Path(__file__).resolve().parents[1]

class ControlPlaneWorkflowTests(unittest.TestCase):
    def test_preview_has_only_read_permissions_and_bot_dispatch(self):
        workflow=(ROOT/".github/workflows/control-plane-preview.yml").read_text()
        self.assertIn("issue_comment:",workflow)
        self.assertIn("github.actor_id == '6056661'",workflow)
        self.assertIn("actions: write",workflow)
        self.assertNotIn("GATEWAY_APP_PRIVATE_KEY",workflow)
        self.assertIn("control-plane-apply.yml/dispatches",workflow)
        self.assertIn("Only the fixed template-seed operation",workflow)

    def test_apply_requires_bot_dispatch_and_protected_environment(self):
        workflow=(ROOT/".github/workflows/control-plane-apply.yml").read_text()
        self.assertIn("github.actor == 'github-actions[bot]'",workflow)
        self.assertIn("github.actor_id == '41898282'",workflow)
        self.assertIn("name: github-admin",workflow)
        self.assertIn("Prevent self-review is not enabled",workflow)
        self.assertIn("deployment-branch-policies",workflow)
        self.assertIn("GATEWAY_APP_PRIVATE_KEY",workflow)
        self.assertIn("client-id: ${{ steps.app-identity.outputs.app_id }}",workflow)
        self.assertNotIn("app-id:",workflow)
        self.assertIn("Load the non-secret GitHub App ID from protected policy",workflow)
        environment_check=workflow.split("Fail closed unless Environment approval controls are configured",1)[1].split("Mint one-repository App token for the seed operation",1)[0]
        self.assertEqual(environment_check.count("\n        env:\n"),1)

    def test_app_id_is_centralized_in_protected_policy(self):
        import json
        policy=json.loads((ROOT/".github/control-plane-policy.json").read_text())
        self.assertEqual(policy["app_id"],6081322)
        workflow=(ROOT/".github/workflows/control-plane-apply.yml").read_text()
        self.assertNotIn("vars.GATEWAY_APP_ID",workflow)
        self.assertIn("steps.app-identity.outputs.app_id",workflow)

    def test_read_only_environment_gate_precedes_write_token(self):
        workflow=(ROOT/".github/workflows/control-plane-apply.yml").read_text()
        self.assertLess(workflow.index("Mint read-only App token"),workflow.index("Fail closed unless Environment approval controls"))
        self.assertLess(workflow.index("Fail closed unless Environment approval controls"),workflow.index("Mint one-repository App token for the seed operation"))
        self.assertIn("permission-administration: read",workflow)
        self.assertIn("permission-administration: write",workflow)

    def test_seed_executor_uses_fixed_repositories_and_pinned_commands(self):
        workflow=(ROOT/".github/workflows/control-plane-apply.yml").read_text()
        self.assertIn('repos/$GITHUB_REPOSITORY/generate',workflow)
        self.assertIn("repositories: github-agent-gateway",workflow)
        self.assertIn("repositories: commands",workflow)
        self.assertIn("repositories: github-project-template",workflow)
        self.assertIn("25ec1d693b8c925dcb2f510def1c7b6362da51be",workflow)
        self.assertIn('"private": false',workflow)
        self.assertIn("MIT License",workflow)
        self.assertIn("is_template=true",workflow)

if __name__=="__main__": unittest.main()
