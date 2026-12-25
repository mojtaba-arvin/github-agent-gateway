from __future__ import annotations

import unittest

from scripts.process_gateway_queue import is_manual_review_candidate


class TargetedFinalizedReceiptTests(unittest.TestCase):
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
