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

    def test_active_gateway_request_is_never_manual_review_candidate(self):
        issue = {"number": 15167, "state": "closed"}
        labels = {"gateway-result-unconfirmed", "gateway-request"}
        self.assertFalse(is_manual_review_candidate(issue, labels, 15167))


if __name__ == "__main__":
    unittest.main()
