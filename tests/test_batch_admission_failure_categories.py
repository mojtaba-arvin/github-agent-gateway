from __future__ import annotations

import unittest

from gateway.batch_admission import BatchAdmissionError
from gateway.batch_duplicate import BatchDuplicateCheckError
from gateway.installation_inventory import InstallationInventoryError
from gateway.target_visibility import PrivateTargetRejected
from scripts.admit_gateway_batch_issue import (
    GitHubAPIError,
    safe_admission_failure_category,
)


class BatchAdmissionFailureCategoryTests(unittest.TestCase):
    def test_categories_are_stable_and_do_not_include_exception_messages(self):
        cases = (
            (PrivateTargetRejected("private repo secret"), "private_target"),
            (BatchDuplicateCheckError("batch body content"), "duplicate_batch_id_check"),
            (InstallationInventoryError("owner/repo inventory detail"), "installation_inventory"),
            (GitHubAPIError(403), "github_api_http_403"),
            (RuntimeError("sensitive API response body"), "state_or_label_readback"),
            (ValueError("request body secret"), "invalid_input"),
            (RuntimeError("inner private target"), "state_or_label_readback"),
        )
        for error, expected in cases:
            with self.subTest(error=type(error).__name__):
                category = safe_admission_failure_category(error)
                self.assertEqual(category, expected)
                self.assertNotIn(str(error), category)

    def test_batch_admission_reports_only_inner_exception_type(self):
        try:
            try:
                raise ValueError("private issue body")
            except ValueError as cause:
                raise BatchAdmissionError("redacted admission failure") from cause
        except BatchAdmissionError as error:
            category = safe_admission_failure_category(error)
        self.assertEqual(category, "batch_admission:ValueError")
        self.assertNotIn("private issue body", category)
        self.assertNotIn("redacted admission failure", category)


if __name__ == "__main__":
    unittest.main()
