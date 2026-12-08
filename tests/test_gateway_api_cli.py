from __future__ import annotations

import unittest

from gateway.api_cli import _safe_execution_error, _safe_task_error
from gateway.api_executor import GitHubAPIError
from gateway.task import TaskError


class SafeTaskErrorTests(unittest.TestCase):
    def test_normalizes_control_characters(self):
        self.assertEqual(_safe_task_error(TaskError("invalid\nrequest\tshape")), "invalid request shape")

    def test_truncates_long_messages(self):
        self.assertEqual(len(_safe_task_error(TaskError("x" * 1000))), 240)

    def test_api_403_diagnostic_includes_stage_and_accepted_permissions_without_body(self):
        error = GitHubAPIError(403, "sensitive repository response body", {
            "X-Accepted-GitHub-Permissions": "administration=read, contents=write"
        })
        error.stage = "active_ruleset_inventory"
        message = _safe_execution_error(error)
        self.assertIn("HTTP 403", message)
        self.assertIn("stage=active_ruleset_inventory", message)
        self.assertIn("accepted_permissions=administration=read, contents=write", message)
        self.assertIn("category=FORBIDDEN", message)
        self.assertNotIn("sensitive repository response body", message)


if __name__ == "__main__":
    unittest.main()
