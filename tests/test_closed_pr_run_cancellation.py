from pathlib import Path
import unittest


class ClosedPullRequestCancellationWorkflowTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/bootstrap-cancel-closed-pr-runs.yml").read_text(encoding="utf-8")
        self.script = workflow.split("script: |", 1)[1]

    def test_stale_close_event_exits_before_listing_or_cancelling_runs(self):
        initial_read = self.script.index("let currentPull = await getPull();")
        initial_guard = self.script.index('if (currentPull.state !== "closed")')
        list_runs = self.script.index("listWorkflowRunsForRepo")
        cancel = self.script.index("cancelWorkflowRun")
        self.assertLess(initial_read, initial_guard)
        self.assertLess(initial_guard, list_runs)
        self.assertLess(initial_guard, cancel)
        self.assertIn("Skipping stale closed event", self.script)

    def test_pr_and_run_are_rechecked_immediately_before_each_cancellation(self):
        loop = self.script.index("for (const candidate of obsolete)")
        run_read = self.script.index("github.rest.actions.getWorkflowRun", loop)
        final_pr_read = self.script.rindex("currentPull = await getPull();")
        final_guard = self.script.rindex('if (currentPull.state !== "closed")')
        cancel = self.script.index("cancelWorkflowRun", loop)
        self.assertLess(loop, run_read)
        self.assertLess(run_read, final_pr_read)
        self.assertLess(final_pr_read, final_guard)
        self.assertLess(final_guard, cancel)
        self.assertIn("stillTargetsPull", self.script)
        self.assertIn("active.has(currentRun.status)", self.script)

    def test_only_exact_pull_request_workflow_runs_are_considered(self):
        self.assertIn('event: "pull_request"', self.script)
        self.assertIn("pull.number === pullNumber", self.script)
        self.assertIn("run.id !== context.runId", self.script)


if __name__ == "__main__":
    unittest.main()
