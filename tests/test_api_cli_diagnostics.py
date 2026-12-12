import unittest

from gateway.api_cli import _execution_error_details
from gateway.api_executor import GitHubAPIError
from gateway.task import TaskError


class StructuredExecutorDiagnosticsTests(unittest.TestCase):
    def test_task_error_preserves_safe_code_stage_and_actionable_summary(self):
        error = TaskError(
            "unique branch content is not preserved on the default branch",
            stage="branch_lifecycle_preflight",
            code="LIFECYCLE_EVIDENCE_INCOMPLETE",
        )
        error.operation = "rest.refs.delete"
        error.capability_id = "GH-005"

        details = _execution_error_details(error)

        self.assertEqual(details["category"], "EXECUTOR_REJECTED")
        self.assertEqual(details["error_code"], "LIFECYCLE_EVIDENCE_INCOMPLETE")
        self.assertEqual(details["stage"], "branch_lifecycle_preflight")
        self.assertIn("rest.refs.delete", details["summary"])
        self.assertIn("GH-005", details["summary"])

    def test_github_http_errors_have_stable_codes_and_default_stage(self):
        error = GitHubAPIError(
            403,
            "sensitive response content must not be published",
            {"x-accepted-github-permissions": "contents=read"},
        )

        details = _execution_error_details(error)

        self.assertEqual(details["category"], "FORBIDDEN")
        self.assertEqual(details["error_code"], "GITHUB_FORBIDDEN")
        self.assertEqual(details["stage"], "github_api_request")
        self.assertEqual(details["accepted_permissions"], "contents=read")
        self.assertNotIn("sensitive response content", details["summary"])

    def test_ambiguous_server_error_is_not_marked_retryable(self):
        details = _execution_error_details(GitHubAPIError(500, "upstream failure", retry_safe=False))

        self.assertEqual(details["category"], "UPSTREAM_ERROR")
        self.assertEqual(details["retryable"], "false")
        self.assertEqual(details["retry_safe"], "false")
        self.assertIn("outcome may be ambiguous", details["summary"])

    def test_explicitly_retry_safe_server_error_is_reported_as_retryable(self):
        details = _execution_error_details(GitHubAPIError(503, "read failed", retry_safe=True))

        self.assertEqual(details["retryable"], "true")
        self.assertEqual(details["retry_safe"], "true")


if __name__ == "__main__":
    unittest.main()
