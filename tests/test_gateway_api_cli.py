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

    def test_api_404_is_classified_as_non_retryable_not_found_without_body(self):
        error = GitHubAPIError(404, "private response body")
        error.stage = "branch_ref_lookup"
        message = _safe_execution_error(error)
        self.assertIn("category=NOT_FOUND", message)
        self.assertIn("HTTP 404", message)
        self.assertIn("stage=branch_ref_lookup", message)
        self.assertIn("retryable=false", message)
        self.assertNotIn("private response body", message)

    def test_rate_limit_and_server_errors_are_marked_retryable(self):
        rate_limit = _safe_execution_error(GitHubAPIError(429, "limited"))
        server_error = _safe_execution_error(GitHubAPIError(503, "unavailable"))
        self.assertIn("category=RATE_LIMITED", rate_limit)
        self.assertIn("retryable=true", rate_limit)
        self.assertIn("category=UPSTREAM_ERROR", server_error)
        self.assertIn("retryable=true", server_error)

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
        self.assertIn("retryable=false", message)
        self.assertNotIn("sensitive repository response body", message)


if __name__ == "__main__":
    unittest.main()
