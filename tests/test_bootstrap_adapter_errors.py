from __future__ import annotations

import unittest
from pathlib import Path

from gateway.bootstrap_adoption import BootstrapAdapterError, _adapter_error
from gateway.api_cli import _execution_error_details


class BootstrapAdapterErrorTests(unittest.TestCase):
    def test_graphql_error_is_preserved_as_a_distinct_category(self):
        exc = type("GitHubAPIError", (ValueError,), {})("GitHub GraphQL rejected the operation")
        result = _adapter_error(exc, "bootstrap_preview")
        self.assertEqual(result.category, "GRAPHQL_ERROR")
        self.assertEqual(result.stage, "bootstrap_preview")

    def test_access_denial_is_distinct_from_graphql_and_validation(self):
        exc = type("GitHubAPIError", (ValueError,), {})("GitHub API request was rejected: 403 permission denied")
        self.assertEqual(_adapter_error(exc, "bootstrap_preview").category, "ACCESS_DENIED")

    def test_plain_value_error_is_classified_not_collapsed_to_its_type(self):
        result = _adapter_error(ValueError("source manifest schema is unsupported"), "bootstrap_preview")
        self.assertEqual(result.category, "SOURCE_INCOMPATIBLE")
        self.assertIn("pinned Bootstrap source", result.summary)

    def test_non_source_value_error_is_validation_error(self):
        result = _adapter_error(ValueError("destination branch name is invalid"), "bootstrap_apply")
        self.assertEqual(result.category, "VALIDATION_ERROR")

    def test_cli_exports_typed_safe_diagnostics(self):
        error = BootstrapAdapterError("GRAPHQL_ERROR", "bootstrap_preview", "GraphQL operation failed")
        details = _execution_error_details(error)
        self.assertEqual(details["category"], "GRAPHQL_ERROR")
        self.assertEqual(details["stage"], "bootstrap_preview")
        self.assertEqual(details["summary"], "GraphQL operation failed")

    def test_source_preflight_errors_keep_a_stable_category(self):
        from gateway.bootstrap_adoption import BootstrapAdapterError
        error = BootstrapAdapterError("SOURCE_INCOMPATIBLE", "bootstrap_source_preflight",
                                      "Pinned Bootstrap source checkout is unavailable.")
        details = _execution_error_details(error)
        self.assertEqual(details["category"], "SOURCE_INCOMPATIBLE")
        self.assertEqual(details["stage"], "bootstrap_source_preflight")

    def test_issue_failure_fallback_never_uses_generic_execution_failed(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/gateway-inbox-apply.yml").read_text()
        self.assertNotIn("EXECUTION_FAILED", workflow)
        self.assertIn("PRE_EXECUTION_FAILURE", workflow)
        self.assertIn("EXECUTOR_FAILURE_UNCLASSIFIED", workflow)

    def test_unknown_exception_does_not_expose_raw_message(self):
        result = _adapter_error(RuntimeError("secret token and raw response body"), "bootstrap_apply")
        self.assertEqual(result.category, "BOOTSTRAP_ADAPTER_ERROR")
        self.assertNotIn("secret", result.summary)
        self.assertNotIn("raw response", result.summary)



    def test_source_default_branch_ref_failure_preserves_stable_code(self):
        exc = ValueError("sanitized source ref error")
        exc.code = "SOURCE_DEFAULT_BRANCH_REF_MISSING"
        result = _adapter_error(exc, "bootstrap_preview")
        self.assertEqual(result.category, "SOURCE_VALIDATION_FAILED")
        self.assertEqual(result.error_code, "SOURCE_DEFAULT_BRANCH_REF_MISSING")
        details = _execution_error_details(result)
        self.assertEqual(details["error_code"], "SOURCE_DEFAULT_BRANCH_REF_MISSING")

    def test_source_non_ancestor_failure_preserves_stable_code(self):
        exc = ValueError("sanitized ancestry error")
        exc.code = "SOURCE_COMMIT_NOT_ANCESTOR"
        result = _adapter_error(exc, "bootstrap_preview")
        self.assertEqual(result.category, "SOURCE_VALIDATION_FAILED")
        self.assertEqual(result.error_code, "SOURCE_COMMIT_NOT_ANCESTOR")

    def test_unknown_exception_is_sanitized_and_non_retryable(self):
        result = _adapter_error(RuntimeError("secret token and raw response body"), "bootstrap_preview")
        self.assertEqual(result.category, "BOOTSTRAP_ADAPTER_ERROR")
        self.assertFalse(result.retryable)
        self.assertNotIn("secret", result.summary)
        self.assertNotIn("raw response", result.summary)

if __name__ == "__main__":
    unittest.main()
