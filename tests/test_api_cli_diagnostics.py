import json
import unittest

from gateway.api_cli import _execution_error_details, _request_validation_diagnostic, _safe_execution_error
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

    def test_validation_diagnostics_identify_expected_branch_sha_field(self):
        field, code = _request_validation_diagnostic(
            TaskError("branch deletion requires the inspected default branch's full lowercase SHA")
        )
        self.assertEqual(field, "params.expected_default_branch_sha")
        self.assertEqual(code, "INVALID_FIELD_VALUE")

    def test_validation_diagnostics_distinguish_unsupported_capability(self):
        field, code = _request_validation_diagnostic(TaskError("unsupported operation"))
        self.assertEqual(field, "operation")
        self.assertEqual(code, "UNSUPPORTED_CAPABILITY")

    def test_validation_diagnostics_distinguish_permission_requirements(self):
        field, code = _request_validation_diagnostic(
            TaskError("required_permissions contains an unsupported permission or access level")
        )
        self.assertEqual(field, "params.required_permissions")
        self.assertEqual(code, "PERMISSION_REQUIREMENT_INVALID")

    def test_validation_diagnostics_distinguish_target_eligibility(self):
        field, code = _request_validation_diagnostic(
            TaskError("target.repository does not match the authenticated workflow input")
        )
        self.assertEqual(field, "target.repository")
        self.assertEqual(code, "TARGET_NOT_ELIGIBLE")

    def test_validation_diagnostics_keep_explicit_field_and_code(self):
        field, code = _request_validation_diagnostic(
            TaskError("invalid branch", field="params.ref", code="BRANCH_NAME_INVALID")
        )
        self.assertEqual(field, "params.ref")
        self.assertEqual(code, "BRANCH_NAME_INVALID")

    def test_branch_content_precondition_has_typed_non_retryable_diagnostics(self):
        error = TaskError(
            "branch has unique tree content not preserved on the default branch; integrate unique changes first",
            stage="branch_content_guard",
            field="params.lifecycle_evidence",
            code="BRANCH_CONTENT_NOT_PRESERVED",
        )
        details = _execution_error_details(error)
        self.assertEqual(details["category"], "EXECUTOR_REJECTED")
        self.assertEqual(details["error_code"], "BRANCH_CONTENT_NOT_PRESERVED")
        self.assertEqual(details["stage"], "branch_content_guard")
        self.assertEqual(details["field"], "params.lifecycle_evidence")
        self.assertEqual(details["retryable"], "false")
        rendered = _safe_execution_error(error)
        self.assertIn("code=BRANCH_CONTENT_NOT_PRESERVED", rendered)
        self.assertIn("stage=branch_content_guard", rendered)
        self.assertIn("field=params.lifecycle_evidence", rendered)

    def test_stale_default_branch_sha_is_distinct_from_content_conflict(self):
        error = TaskError(
            "default branch SHA changed after lifecycle review",
            stage="branch_ref_precondition",
            field="params.expected_default_branch_sha",
            code="STALE_DEFAULT_BRANCH_SHA",
        )
        details = _execution_error_details(error)
        self.assertEqual(details["error_code"], "STALE_DEFAULT_BRANCH_SHA")
        self.assertEqual(details["stage"], "branch_ref_precondition")
        self.assertEqual(details["field"], "params.expected_default_branch_sha")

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

    def test_github_403_exposes_only_sanitized_authorization_message(self):
        token = "ghp_abcdefghijklmnopqrstuvwxyz1234567890"
        error = GitHubAPIError(
            403,
            json.dumps({
                "message": f"Resource not accessible by integration {token}",
                "documentation_url": "https://docs.github.com/",
            }),
        )

        details = _execution_error_details(error)

        self.assertEqual(details["category"], "FORBIDDEN")
        self.assertIn("Safe authorization detail:", details["summary"])
        self.assertIn("Resource not accessible by integration", details["summary"])
        self.assertIn("REDACTED TOKEN", details["summary"])
        self.assertNotIn(token, details["summary"])
        self.assertNotIn("documentation_url", details["summary"])

    def test_github_422_exposes_only_sanitized_validation_message(self):
        error = GitHubAPIError(
            422,
            json.dumps({
                "message": "Validation Failed",
                "errors": [{
                    "resource": "Workflow",
                    "field": "inputs",
                    "code": "custom",
                    "message": "Unexpected input(s) provided: gateway_request_id",
                }],
                "documentation_url": "https://docs.github.com/",
            }),
        )

        details = _execution_error_details(error)

        self.assertEqual(details["category"], "VALIDATION_FAILED")
        self.assertIn("Safe validation detail:", details["summary"])
        self.assertIn("gateway_request_id", details["summary"])
        self.assertNotIn("documentation_url", details["summary"])

    def test_github_422_validation_message_redacts_credentials(self):
        token = "ghp_abcdefghijklmnopqrstuvwxyz1234567890"
        error = GitHubAPIError(
            422,
            json.dumps({
                "message": "Validation Failed",
                "errors": [{
                    "field": "inputs",
                    "code": "custom",
                    "message": f"Rejected value {token}",
                }],
            }),
        )

        details = _execution_error_details(error)

        self.assertIn("REDACTED TOKEN", details["summary"])
        self.assertNotIn(token, details["summary"])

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
