from __future__ import annotations

import json
import unittest

from gateway.bootstrap_repository_admin_record import _audit_from_issue, _gh024_from_issue, _serialize_manifest, _terminal_result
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


class GatewayAutoMergeAuthorizationClient:
    def __init__(self, *, author_id=6056661, status="ok"):
        self.request_id = "gateway-20261217-enable-auto-merge-01"
        self.issue = {
            "state": "closed",
            "user": {"id": author_id},
            "body": "gateway-request:v1\n" + json.dumps({
                "request_id": self.request_id,
                "operation": "rest.repository.auto_merge.update",
                "target": {"repository": REPOSITORY},
                "params": {"allow_auto_merge": True},
            }),
        }
        result = {
            "capability_id": "GH-024",
            "operation": "rest.repository.auto_merge.update",
            "repository": REPOSITORY,
            "request_id": self.request_id,
            "status": status,
            "data": {"verified": True, "allow_auto_merge": True} if status == "ok" else {},
        }
        body = (
            "gateway-result:v1\n\nRequest: " + self.request_id + "\n"
            + ("Status: ok\n" if status == "ok" else "Status: failed\n")
            + "Workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/123\n"
            + ("\nJSON result:\n" + json.dumps(result) if status == "ok" else "")
        )
        self.comments = [{"id": 999, "body": body}]

    def get(self, path):
        return self.issue

    def paginate(self, path):
        return self.comments


class GatewayAutoMergeAuthorizationTests(unittest.TestCase):
    def test_successful_terminal_gh024_is_bound_to_admin_authorization_and_true_readback(self):
        result = _gh024_from_issue(
            GatewayAutoMergeAuthorizationClient(), 8081, 8081, REPOSITORY, 6056661, True
        )
        self.assertEqual(result["terminal_status"], "ok")
        self.assertEqual(result["issue_number"], result["authorization_issue_number"])
        self.assertTrue(result["data"]["verified"])
        self.assertIs(result["readback_value"], True)
        self.assertIn("#issuecomment-999", result["result_url"])

    def test_failed_gh024_remains_failed_even_when_later_readback_is_true(self):
        result = _gh024_from_issue(
            GatewayAutoMergeAuthorizationClient(status="failed"),
            8081, 8081, REPOSITORY, 6056661, True
        )
        self.assertEqual(result["terminal_status"], "failed")
        self.assertIs(result["readback_value"], True)

    def test_gh024_authorization_must_be_authored_by_authenticated_actor(self):
        with self.assertRaises(TaskError):
            _gh024_from_issue(
                GatewayAutoMergeAuthorizationClient(author_id=999),
                8081, 8081, REPOSITORY, 6056661, True
            )

    def test_gh024_request_issue_must_be_explicit_authorization_issue(self):
        with self.assertRaises(TaskError):
            _gh024_from_issue(
                GatewayAutoMergeAuthorizationClient(), 8081, 8082, REPOSITORY, 6056661, True
            )


    def test_manifest_serialization_preserves_existing_key_order(self):
        manifest = {"schema_version": 2, "repository": REPOSITORY, "verification": {}, "repository_administration": {}}
        serialized = _serialize_manifest(manifest)
        self.assertLess(serialized.index('"schema_version"'), serialized.index('"repository"'))
        self.assertLess(serialized.index('"repository"'), serialized.index('"verification"'))
        self.assertLess(serialized.index('"verification"'), serialized.index('"repository_administration"'))
        self.assertTrue(serialized.endswith("\\n"))


if __name__ == "__main__":
    unittest.main()
