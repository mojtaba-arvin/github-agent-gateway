from pathlib import Path
import unittest


class ClosedPullRequestCancellationWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.workflow = Path(__file__).parents[1] / ".github" / "workflows" / "bootstrap-cancel-closed-pr-runs.yml"
        self.source = self.workflow.read_text(encoding="utf-8")

    def test_stale_close_event_checks_live_pr_state_before_listing_runs(self):
        live_state_read = self.source.index("const pull = await github.rest.pulls.get")
        state_guard = self.source.index('if (pull.data.state !== "closed")')
        run_listing = self.source.index("github.rest.actions.listWorkflowRunsForRepo")
        self.assertLess(live_state_read, state_guard)
        self.assertLess(state_guard, run_listing)
        self.assertIn("Skipping stale closed event", self.source)

    def test_pr_state_is_rechecked_before_each_cancellation(self):
        loop = self.source.index("for (const run of obsolete)")
        reread = self.source.index("const currentPull = await github.rest.pulls.get", loop)
        guard = self.source.index('if (currentPull.data.state !== "closed")', loop)
        cancel = self.source.index("github.rest.actions.cancelWorkflowRun", loop)
        self.assertLess(loop, reread)
        self.assertLess(reread, guard)
        self.assertLess(guard, cancel)
        self.assertIn("it was reopened during cleanup", self.source)


if __name__ == "__main__":
    unittest.main()
