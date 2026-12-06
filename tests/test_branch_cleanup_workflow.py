from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]

class GuardedBranchCleanupTests(unittest.TestCase):
    def test_workflow_is_owner_only_issue_comment_job_on_main(self):
        workflow = (ROOT / ".github/workflows/branch-cleanup.yml").read_text(encoding="utf-8")
        self.assertIn("issue_comment:", workflow)
        self.assertIn("github.ref == 'refs/heads/main'", workflow)
        self.assertIn("github.actor_id == '6056661'", workflow)
        self.assertIn("gateway-branch-cleanup:v1", workflow)
        self.assertIn("contents: write", workflow)
        self.assertIn("persist-credentials: false", workflow)

    def test_script_has_fixed_allowlist_and_never_targets_active_feature_branch(self):
        script = (ROOT / ".github/agent-tasks/cleanup-superseded-branches.sh").read_text(encoding="utf-8")
        entries = re.findall(r"^([a-z0-9][a-z0-9/-]*)\|([0-9a-f]{40})\|([0-9]+)\|([0-9]+)$", script, re.M)
        self.assertEqual(len(entries), 15)
        branches = {entry[0] for entry in entries}
        self.assertNotIn("main", branches)
        self.assertNotIn("feat/issue-27-isolated-privileged-executors", branches)
        self.assertIn("chore/issue-undefined-cleanup-superseded-branches", branches)
        self.assertIn("merged_at", script)
        self.assertIn("protected", script)
        self.assertIn("gh pr list", script)
        self.assertIn("VERIFIED ABSENT", script)
        self.assertIn('state_reason")=="completed"', script)
        self.assertIn('pulls/68', script)
        self.assertIn('5341146785be34cdf140892a7c965c1099321fc3', script)

    def test_task_v1_remains_read_only_and_separate(self):
        workflow = (ROOT / ".github/workflows/agent-task.yml").read_text(encoding="utf-8")
        task = (ROOT / "gateway/task.py").read_text(encoding="utf-8")
        self.assertIn("contents: read", workflow)
        self.assertNotIn("cleanup-branches", task)
        self.assertIn('TASK_TYPES = frozenset({"inspect", "test", "build"})', task)

if __name__ == "__main__":
    unittest.main()
