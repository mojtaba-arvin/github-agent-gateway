from __future__ import annotations

import unittest

from scripts.process_gateway_queue import is_manual_review_candidate, should_load_issue_comments


class TargetedFinalizedReceiptTests(unittest.TestCase):
    def test_closed_finalized_receipt_comments_load_only_for_exact_manual_review_target(self):
        issue = {"number": 15792, "state": "closed", "labels": [{"name": "gateway-result-unconfirmed"}]}
        self.assertTrue(should_load_issue_comments(issue, "manual_review", 15792))
        self.assertFalse(should_load_issue_comments(issue, "manual_review", 15793))
        self.assertFalse(should_load_issue_comments(issue, "orphan_reconcile"))

    def test_open_manual_review_comments_continue_to_load_without_target(self):
        issue = {"number": 123, "state": "open", "labels": [{"name": "gateway-reconciliation-required"}]}
        self.assertTrue(should_load_issue_comments(issue, "manual_review"))
        request = {"number": 123, "state": "open", "labels": [{"name": "gateway-request"}]}
        self.assertFalse(should_load_issue_comments(request, "manual_review", 123))

    def test_open_manual_review_issue_remains_eligible(self):
        issue = {"number": 123, "state": "open"}
        self.assertTrue(is_manual_review_candidate(issue, {"gateway-reconciliation-required"}))

    def test_closed_unconfirmed_receipt_requires_exact_targeted_number(self):
        issue = {"number": 15167, "state": "closed"}
        labels = {"gateway-result-unconfirmed"}
        self.assertFalse(is_manual_review_candidate(issue, labels))
        self.assertFalse(is_manual_review_candidate(issue, labels, 15168))
        self.assertTrue(is_manual_review_candidate(issue, labels, 15167))

    def test_closed_finalized_gateway_request_is_eligible_only_for_exact_target(self):
        issue = {"number": 15167, "state": "closed"}
        labels = {"gateway-result-unconfirmed", "gateway-request"}
        self.assertFalse(is_manual_review_candidate(issue, labels, 15168))
        self.assertTrue(is_manual_review_candidate(issue, labels, 15167))

    def test_open_gateway_request_is_never_manual_review_candidate(self):
        issue = {"number": 15167, "state": "open"}
        labels = {"gateway-result-unconfirmed", "gateway-request"}
        self.assertFalse(is_manual_review_candidate(issue, labels, 15167))

    def test_closed_gateway_request_without_finalized_unconfirmed_label_is_excluded(self):
        issue = {"number": 15167, "state": "closed"}
        labels = {"gateway-request", "gateway-reconciliation-required"}
        self.assertFalse(is_manual_review_candidate(issue, labels, 15167))


if __name__ == "__main__":
    unittest.main()
