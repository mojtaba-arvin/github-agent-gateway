from __future__ import annotations
from pathlib import Path
import unittest

ROOT=Path(__file__).resolve().parents[1]


class ControlPlaneWorkflowTests(unittest.TestCase):
    def test_preview_is_read_only_and_dispatches_validated_operation(self):
        workflow=(ROOT/".github/workflows/control-plane-preview.yml").read_text()
        self.assertIn("issue_comment:",workflow)
        self.assertIn("github.actor_id == '6056661'",workflow)
        self.assertIn("actions: write",workflow)
        self.assertNotIn("GATEWAY_APP_PRIVATE_KEY",workflow)
        self.assertIn("control-plane-apply.yml/dispatches",workflow)
        self.assertIn("repository.update_metadata",workflow)
        self.assertIn("out.write(f\"operation={request.operation}",workflow)
        self.assertIn("operation:$operation",workflow)
        self.assertIn("Reject completed metadata request replay",workflow)
        self.assertNotIn("Only the fixed template-seed operation",workflow)

    def test_seed_apply_retains_existing_environment_and_app_guards(self):
        workflow=(ROOT/".github/workflows/control-plane-apply.yml").read_text()
        self.assertIn("github.actor == 'github-actions[bot]'",workflow)
        self.assertIn("github.actor_id == '41898282'",workflow)
        self.assertIn("name: github-admin",workflow)
        self.assertIn("Prevent self-review is not enabled",workflow)
        self.assertIn("deployment-branch-policies",workflow)
        self.assertIn("GATEWAY_APP_PRIVATE_KEY",workflow)
        self.assertIn("client-id: ${{ vars.GATEWAY_APP_ID }}",workflow)
        self.assertIn("BLOCKED_APP_NOT_CONFIGURED",workflow)
        environment_check=workflow.split("Fail closed unless Environment approval controls are configured",1)[1].split("Mint one-repository App token for the seed operation",1)[0]
        self.assertEqual(environment_check.count("\n        env:\n"),1)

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

    def test_metadata_executor_is_fixed_scoped_and_replay_safe(self):
        workflow=(ROOT/".github/workflows/control-plane-apply.yml").read_text()
        self.assertIn("options: [repository.publish_template_seed, repository.update_metadata]",workflow)
        self.assertIn("apply-metadata:",workflow)
        metadata=workflow.split("  apply-metadata:",1)[1]
        self.assertIn("inputs.operation == 'repository.update_metadata'",metadata)
        self.assertIn("name: github-admin",metadata)
        self.assertNotIn("METADATA_ADMIN_GATE_SENTINEL",metadata)
        self.assertNotIn("METADATA_ADMIN_APP_PRIVATE_KEY",metadata)
        self.assertIn("Require the existing Gateway App credentials",metadata)
        self.assertIn("Enforce main-ref execution",metadata)
        self.assertIn("github.ref == 'refs/heads/main'",metadata)
        self.assertIn('test "$GITHUB_REF" = "refs/heads/main"',metadata)
        self.assertNotIn("configured GitHub App is not the installation on this Gateway repository",metadata)
        self.assertNotIn("required-reviewer",metadata)
        self.assertNotIn("deployment-branch-policies",metadata)
        self.assertIn("Enforce main-ref execution",metadata)
        self.assertNotIn("Mint read-only App token for existing admin Environment verification",metadata)
        self.assertIn("vars.GATEWAY_APP_ID",metadata)
        self.assertIn("secrets.GATEWAY_APP_PRIVATE_KEY",metadata)
        self.assertIn("repositories: github-agent-gateway",metadata)
        self.assertNotIn("permission-administration: read",metadata)
        self.assertIn("permission-administration: write",metadata)
        self.assertIn("permission-metadata: read",metadata)
        self.assertIn("metadata request ID has already been completed",metadata)
        self.assertIn("rollback read-back differs from original metadata",metadata)
        self.assertIn("gateway-admin-audit:v1",metadata)
        self.assertNotIn("curl ",metadata)
        self.assertNotIn("graphql",metadata.lower())
        self.assertFalse((ROOT/".github/workflows/metadata-admin.yml").exists())
        self.assertFalse((ROOT/"templates/metadata-admin.yml").exists())
        self.assertFalse((ROOT/"gateway/metadata_cli.py").exists())
        self.assertFalse((ROOT/"schemas/metadata-admin-v1.schema.json").exists())


if __name__=="__main__":
    unittest.main()
