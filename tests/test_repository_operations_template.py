from __future__ import annotations

from pathlib import Path
import unittest

from gateway.repository_ops import DISPATCH_MARKER, DELETE_MARKER, parse_workflow_dispatch_request, parse_branch_delete_request
from gateway.task import TaskError

ROOT = Path(__file__).resolve().parents[1]


class RepositoryOperationsTemplateTests(unittest.TestCase):
    def test_workflow_uses_read_only_preview_and_separate_write_jobs(self):
        workflow = (ROOT / "templates/repository-operations.yml").read_text(encoding="utf-8")
        preview = workflow.split("  preview:", 1)[1].split("  dispatch:", 1)[0]
        dispatch = workflow.split("  dispatch:", 1)[1].split("  delete-branch:", 1)[0]
        deletion = workflow.split("  delete-branch:", 1)[1]
        self.assertIn("contents: read", preview)
        self.assertNotIn("contents: write", preview)
        self.assertIn("actions: write", dispatch)
        self.assertNotIn("contents: write", dispatch)
        self.assertIn("contents: write", deletion)
        self.assertIn("environment:", deletion)
        self.assertIn("github-admin", deletion)
        self.assertIn("Prevent self-review", deletion)
        self.assertIn("independent Environment reviewer identity", deletion)
        self.assertNotIn("environment:", dispatch)

    def test_dispatch_is_digest_bound_to_default_branch_and_allowlist(self):
        workflow = (ROOT / "templates/repository-operations.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("run-name:", workflow)
        self.assertIn("request_id_input", workflow)
        self.assertIn("DEFAULT_BRANCH_HEAD", workflow)
        self.assertIn("EXPECTED_DIGEST", workflow)
        self.assertIn("actions/workflows/", workflow)
        self.assertIn('"ref": "default_branch"', (ROOT / "templates/repository-operations-policy.example.json").read_text(encoding="utf-8"))

    def test_all_jobs_use_the_target_policy_gateway_sha_and_authenticated_checkout(self):
        workflow = (ROOT / "templates/repository-operations.yml").read_text(encoding="utf-8")
        self.assertEqual(workflow.count("Read pinned Gateway source revision"), 4)
        self.assertEqual(workflow.count("Check out pinned Gateway operation contracts"), 4)
        self.assertIn('policy.get("gateway_ref","")', workflow)
        self.assertIn("agent policy must pin a full immutable Gateway SHA", workflow)
        self.assertNotIn("GATEWAY_SOURCE_SHA:", workflow)
        self.assertNotIn('git clone --quiet --filter=blob:none --no-checkout "https://github.com/$GITHUB_REPOSITORY.git" source', workflow)
        self.assertEqual(workflow.count("path: source/gateway-src"), 2)
        self.assertIn("working-directory: source", workflow)

    def test_branch_delete_revalidates_sha_protection_and_open_prs(self):
        workflow = (ROOT / "templates/repository-operations.yml").read_text(encoding="utf-8")
        self.assertIn("req.branch == default_branch", workflow)
        self.assertIn("req.expected_sha", workflow)
        self.assertIn('branch_data.get("protected") is True', workflow)
        self.assertIn("open_pr_numbers", workflow)
        self.assertIn("git/refs/heads/", workflow)
        self.assertIn("ref still exists after deletion", workflow)


if __name__ == "__main__":
    unittest.main()
