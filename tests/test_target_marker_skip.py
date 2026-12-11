from pathlib import Path
import unittest


class TargetMarkerSkipTests(unittest.TestCase):
    def test_non_dispatch_results_skip_all_marker_side_effects(self):
        root=Path(__file__).resolve().parents[1]
        workflow=(root/".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        self.assertIn('if result.get("status") != "dispatched":',workflow)
        self.assertIn('if [[ -f gateway-target-run-comment.txt ]]; then',workflow)
        self.assertIn('gh api --method POST "repos/$GITHUB_REPOSITORY/issues/$ISSUE_NUMBER/comments"',workflow)


if __name__ == "__main__":
    unittest.main()
