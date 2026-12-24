"""Tests for exact manual-review workflow dispatch selection."""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from scripts import reconcile_gateway_manual_review as runner


class ManualReviewDispatchSelectionTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GATEWAY_RECONCILE_ISSUE_NUMBERS": "13935,14226",
            "QUEUE_SCAN_MODE": "all",
            "GATEWAY_RECONCILE_ISSUE_NUMBER": "999",
        }, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        os.environ.pop("GATEWAY_MANUAL_REVIEW_ISSUE_NUMBER", None)

    def test_explicit_batch_runs_manual_review_for_each_exact_issue(self):
        observed = []

        def queue_main():
            observed.append((
                os.environ.get("QUEUE_SCAN_MODE"),
                os.environ.get("GATEWAY_MANUAL_REVIEW_ISSUE_NUMBER"),
                os.environ.get("GATEWAY_RECONCILE_ISSUE_NUMBER"),
            ))
            return 0

        with patch.object(runner, "queue_main", side_effect=queue_main) as run:
            self.assertEqual(runner.main(), 0)

        self.assertEqual(observed, [
            ("manual_review", "13935", None),
            ("manual_review", "14226", None),
        ])
        self.assertEqual(run.call_count, 2)
        self.assertNotIn("GATEWAY_MANUAL_REVIEW_ISSUE_NUMBER", os.environ)

    def test_nonzero_result_stops_batch_and_preserves_exact_selection(self):
        observed = []

        def queue_main():
            observed.append(os.environ.get("GATEWAY_MANUAL_REVIEW_ISSUE_NUMBER"))
            return 7

        with patch.object(runner, "queue_main", side_effect=queue_main):
            self.assertEqual(runner.main(), 7)

        self.assertEqual(observed, ["13935"])

    def test_duplicate_issue_numbers_are_rejected_before_processing(self):
        os.environ["GATEWAY_RECONCILE_ISSUE_NUMBERS"] = "13935,13935"
        with patch.object(runner, "queue_main") as run:
            with self.assertRaises(SystemExit):
                runner.main()
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
