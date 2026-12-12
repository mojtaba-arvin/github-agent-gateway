from pathlib import Path
import unittest


class DuplicateValidationMetricsTests(unittest.TestCase):
    def test_apply_duplicate_validation_reports_page_counts_and_elapsed_time(self):
        root=Path(__file__).resolve().parents[1]
        workflow=(root/".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        start=workflow.index("Reject duplicate request IDs and completed replays")
        end=workflow.index("Mint installation-wide metadata-read token for GH-023 only",start)
        step=workflow[start:end]
        self.assertIn("DUPLICATE_VALIDATION_STARTED_MS",step)
        self.assertIn("DUPLICATE_VALIDATION_ELAPSED_MS",step)
        self.assertIn("export DUPLICATE_VALIDATION_ELAPSED_MS",step)
        self.assertIn("comment_pages=",step)
        self.assertIn("comments=",step)
        self.assertIn("issue_pages=",step)
        self.assertIn("issues_scanned=",step)
        self.assertIn("base_api_reads=2",step)
        self.assertEqual(step.count('gh api --paginate --slurp "repos/$GITHUB_REPOSITORY/issues?state=all&per_page=100"'),1)

    def test_duplicate_and_terminal_replay_guards_remain_mandatory(self):
        root=Path(__file__).resolve().parents[1]
        workflow=(root/".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        self.assertIn("GATEWAY_REPLAY_REJECTED",workflow)
        self.assertIn("request_id is already present in another Gateway Issue",workflow)
        helper=(root/"scripts/check_apply_replay.py").read_text(encoding="utf-8")
        self.assertIn("scripts/check_apply_replay.py",workflow)
        self.assertIn("BOOTSTRAP_APPLY_REPLAY_REJECTED",helper)
        self.assertIn("template_update_apply",helper)
        self.assertIn("no replay is permitted",workflow)


if __name__ == "__main__":
    unittest.main()
