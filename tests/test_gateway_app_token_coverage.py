from __future__ import annotations

import unittest
from pathlib import Path

from scripts.process_gateway_queue import validation_environment

ROOT = Path(__file__).resolve().parents[1]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


class GatewayAppTokenCoverageTests(unittest.TestCase):
    def test_queue_preflight_receives_the_gateway_local_control_plane_token_under_its_contract_name(self):
        env = validation_environment("scoped-app-token", {"GITHUB_TOKEN": "stale-token", "OTHER": "kept"})
        self.assertEqual(env["GH_TOKEN"], "scoped-app-token")
        self.assertEqual(env["GATEWAY_APP_TOKEN"], "scoped-app-token")
        self.assertNotIn("GITHUB_TOKEN", env)
        self.assertEqual(env["OTHER"], "kept")

    def test_gateway_inbox_control_plane_uses_repo_scoped_github_token(self):
        preview = read(".github/workflows/gateway-inbox-preview.yml")
        queue = read(".github/workflows/gateway-inbox-queue.yml")
        apply = read(".github/workflows/gateway-inbox-apply.yml")
        self.assertIn("issues: write", preview)
        self.assertIn("actions: write", preview)
        self.assertIn('GH_TOKEN: ${{ github.token }}', preview)
        self.assertIn('GATEWAY_APP_TOKEN: ${{ github.token }}', preview)
        if "  wake_queue:" in preview:
            preview_admission, wake_queue = preview.split("  wake_queue:", 1)
            self.assertNotIn("actions/create-github-app-token@", preview_admission)
            self.assertIn("actions/create-github-app-token@", wake_queue)
            self.assertIn("id: actions-read-token", wake_queue)
            self.assertIn("permission-actions: read", wake_queue)
            self.assertIn('GATEWAY_ACTIONS_READ_TOKEN: ${{ steps.actions-read-token.outputs.token }}', wake_queue)
            self.assertIn('GH_TOKEN: ${{ steps.gateway-app-token.outputs.token }}', wake_queue)
        else:
            self.assertNotIn("actions/create-github-app-token@", preview)
        self.assertIn("issues: write", queue)
        self.assertIn('GH_TOKEN: ${{ github.token }}', queue)
        self.assertIn("actions/create-github-app-token@", queue)
        self.assertIn("id: actions-read-token", queue)
        self.assertIn("permission-metadata: read", queue)
        self.assertIn("permission-actions: read", queue)
        self.assertIn('GATEWAY_ACTIONS_READ_TOKEN: ${{ steps.actions-read-token.outputs.token }}', queue)
        self.assertIn("issues: write", apply)
        self.assertIn('GH_TOKEN: ${{ github.token }}', apply)
        self.assertIn('GATEWAY_DISCOVERY_TOKEN: ${{ steps.gateway-audit-read-token.outputs.token || steps.gateway-source-read-token.outputs.token || steps.gateway-app-token.outputs.token }}', apply)
        self.assertIn('GH_APP_TOKEN: ${{ steps.release-app-token.outputs.token || steps.installation-token.outputs.token || steps.app-token.outputs.token }}', apply)

    def test_adr_0007_documents_separate_queue_wake_and_inventory_tokens(self):
        adr = read("docs/architecture/decisions/ADR-0007-app-api-capacity-efficiency.md")
        self.assertIn("durable queue-record writes continue to use", adr)
        self.assertIn("queue wake-up and stale queue-worker cancellation", adr)
        self.assertIn("Metadata:read and Actions:write", adr)
        self.assertIn("Metadata:read and Actions:read", adr)
        self.assertNotIn("explicit workflow dispatch, and cancellation continue to use", adr)

    def test_other_privileged_gateway_workflows_keep_their_app_tokens(self):
        paths = [
            ".github/workflows/gateway-inbox-ack.yml",
            ".github/workflows/gateway-private-run-cleanup.yml",
            ".github/workflows/projects-v2-app.yml",
            ".github/workflows/gateway-privacy-scrub.yml",
            ".github/workflows/one-time-obsolete-branch-cleanup.yml",
            ".github/workflows/openstrategist-evidence-ingestion.yml",
            ".github/workflows/control-plane-preview.yml",
            ".github/workflows/control-plane-apply.yml",
        ]
        for path in paths:
            with self.subTest(path=path):
                workflow = read(path)
                self.assertIn("actions/create-github-app-token@", workflow)
                self.assertNotIn("github.token", workflow)

    def test_privacy_scrub_requests_only_its_issue_and_actions_permissions(self):
        workflow = read(".github/workflows/gateway-privacy-scrub.yml")
        self.assertIn("permission-metadata: read", workflow)
        self.assertIn("permission-issues: write", workflow)
        self.assertIn("permission-actions: write", workflow)
        self.assertEqual(workflow.count("steps.gateway-app-token.outputs.token"), 3)

    def test_control_plane_each_job_mints_its_own_issue_scoped_app_token(self):
        workflow = read(".github/workflows/control-plane-apply.yml")
        self.assertEqual(workflow.count("id: gateway-app-token"), 2)
        self.assertEqual(workflow.count("steps.gateway-app-token.outputs.token"), 4)
        self.assertEqual(workflow.count("permission-issues: write"), 2)
        self.assertIn("permission-metadata: read", workflow)

    def test_control_plane_preview_uses_app_for_dispatch(self):
        workflow = read(".github/workflows/control-plane-preview.yml")
        self.assertIn("permission-issues: read", workflow)
        self.assertIn("permission-actions: write", workflow)
        self.assertEqual(workflow.count("steps.gateway-app-token.outputs.token"), 4)

    def test_evidence_ingestion_keeps_destination_and_gateway_inbox_tokens_separate(self):
        workflow = read(".github/workflows/openstrategist-evidence-ingestion.yml")
        self.assertIn("id: gateway-inbox-token", workflow)
        self.assertIn("permission-issues: write", workflow)
        self.assertIn("steps.gateway-inbox-token.outputs.token", workflow)
        self.assertIn("id: destination-read-token", workflow)
        self.assertIn("steps.destination-read-token.outputs.token", workflow)
        self.assertIn("permission-contents: read", workflow)
        self.assertNotIn("permission-contents: write", workflow)
        self.assertNotIn("github.token", workflow)

    def test_legacy_branch_cleanup_uses_exact_app_permissions(self):
        workflow = read(".github/workflows/one-time-obsolete-branch-cleanup.yml")
        self.assertIn("permission-contents: write", workflow)
        self.assertIn("permission-pull-requests: read", workflow)
        self.assertIn("steps.gateway-app-token.outputs.token", workflow)

    def test_retry_queue_and_private_cleanup_declare_correlated_dispatch_inputs(self):
        queue = read(".github/workflows/gateway-inbox-queue.yml")
        self.assertIn("gateway_request_id:", queue)
        self.assertIn("run-name: Gateway Issue Inbox Apply queue / ${{ inputs.gateway_request_id || inputs.gateway_recovery_request_id || github.run_id }}", queue)
        self.assertIn("gateway_recovery_request_id:", queue)
        self.assertIn("inputs.gateway_recovery_request_id", queue)
        cleanup = read(".github/workflows/gateway-private-run-cleanup.yml")
        self.assertIn("gateway_request_id:", cleanup)
        self.assertIn("run-name: Gateway privacy cleanup / ${{ inputs.gateway_request_id }}", cleanup)

    def test_intentional_github_token_uses_remain_target_local_or_read_only(self):
        policy = read(".github/workflows/policy.yml")
        self.assertIn("GITHUB_TOKEN: ${{ github.token }}", policy)
        self.assertIn("pull-requests: read", policy)
        commit_job = policy.split("  commit-messages:", 1)[1].split("  pr-gate:", 1)[0]
        self.assertNotIn("actions/create-github-app-token@", commit_job)
        self.assertNotIn("gateway-read-token", commit_job)
        target_task = read(".github/workflows/agent-task.yml")
        self.assertIn("GITHUB_TOKEN: ${{ github.token }}", target_task)
        template_update = read(".github/workflows/template-update.yml")
        if "Deprecated target-local Bootstrap template updater" in template_update:
            self.assertIn("permissions:\n  contents: read", template_update)
            self.assertNotIn("GH_TOKEN: ${{ github.token }}", template_update)
            self.assertNotIn("contents: write", template_update)
            self.assertIn("bootstrap.adoption operation=template_update_preview", template_update)
        else:
            self.assertIn("GH_TOKEN: ${{ github.token }}", template_update)


if __name__ == "__main__":
    unittest.main()
