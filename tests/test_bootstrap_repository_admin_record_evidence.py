from __future__ import annotations

import json
import unittest

from gateway.bootstrap_repository_admin_record import _audit_from_issue, _terminal_result
from gateway.task import TaskError

REPOSITORY = "mojtaba-arvin/resilient-delivery"
REQUEST_ID = "gateway-20261218-audit-retry2-resilient-delivery"
IDEMPOTENCY_KEY = "a" * 64
MERGE_SHA = "b" * 40


def terminal_comment():
    data = {
        "mode": "repository_admin_audit",
        "status": "NOT_CONFIGURED",
        "audit_status": "NOT_CONFIGURED",
        "request_id": REQUEST_ID,
        "idempotency_key": IDEMPOTENCY_KEY,
        "target_repository": REPOSITORY,
        "target_repository_id": 123,
        "merged_pr_number": 259,
        "merge_sha": MERGE_SHA,
    }
    result = {
        "status": "ok",
        "operation": "bootstrap.adoption",
        "repository": REPOSITORY,
        "request_id": REQUEST_ID,
        "data": data,
    }
    return "gateway-result:v1\nRequest: " + REQUEST_ID + "\nJSON result:\n" + json.dumps(result)


class GatewayAuditClient:
    def __init__(self, *, comments=None, body=None):
        self.comments = [{"body": terminal_comment()}] if comments is None else comments
        self.body = body or (
            "gateway-request:v1\n" + json.dumps({
                "request_id": REQUEST_ID,
                "operation": "bootstrap.adoption",
                "target": {"repository": REPOSITORY},
                "params": {
                    "operation": "repository_admin_audit",
                    "merged_pr_number": 259,
                    "merge_sha": MERGE_SHA,
                },
            })
        )

    def get(self, path):
        return {"state": "closed", "body": self.body}

    def paginate(self, path):
        return self.comments


class RepositoryAdminRecordEvidenceTests(unittest.TestCase):
    def test_exact_terminal_audit_result_is_accepted(self):
        data = _audit_from_issue(
            GatewayAuditClient(), 8377, REQUEST_ID, IDEMPOTENCY_KEY,
            REPOSITORY, 259, MERGE_SHA,
        )
        self.assertEqual(data["audit_status"], "NOT_CONFIGURED")
        self.assertEqual(data["target_repository_id"], 123)

    def test_missing_terminal_result_is_rejected(self):
        with self.assertRaises(TaskError):
            _audit_from_issue(
                GatewayAuditClient(comments=[]), 8377, REQUEST_ID, IDEMPOTENCY_KEY,
                REPOSITORY, 259, MERGE_SHA,
            )

    def test_duplicate_terminal_results_are_rejected(self):
        comment = {"body": terminal_comment()}
        with self.assertRaises(TaskError):
            _terminal_result([comment, comment], REQUEST_ID)

    def test_wrong_merge_binding_is_rejected(self):
        with self.assertRaises(TaskError):
            _audit_from_issue(
                GatewayAuditClient(), 8377, REQUEST_ID, IDEMPOTENCY_KEY,
                REPOSITORY, 260, MERGE_SHA,
            )


if __name__ == "__main__":
    unittest.main()
