from __future__ import annotations

import json
import unittest

from gateway.api_contract import request_digest, release_workflow_idempotency_key
from gateway.release_retry import (
    SAFE_RETRY_REASON,
    SAFE_RETRY_RESOLUTION,
    ReleaseRetryValidationError,
    verify_release_retry_predecessor,
)

REQUEST_BODY = """gateway-request:v1
{
  "schema_version": 1,
  "request_id": "bootstrap-release-20261225-055900",
  "operation": "rest.releases.publish_from_workflow",
  "target": {"repository": "mojtaba-arvin/github-repository-bootstrap"},
  "params": {
    "tag_name": "v1.0.9",
    "target_sha": "4f3b7fad6e5a3d1ce0d53601d7e7d2ce0ef3b059",
    "tag_message": "Bootstrap v1.0.9 release",
    "body": "## [1.0.9] - 2026-12-25\\n\\n### Fixed\\n- Keep Preview non-mutating.",
    "workflow_path": ".github/workflows/release-distribution.yml",
    "artifact_name": "bootstrap-1.0.9-distribution",
    "tag_input": "source_tag",
    "version_file": "VERSION",
    "changelog_file": "CHANGELOG.md",
    "tag_prefix": "v",
    "poll_timeout_seconds": 900
  }
}"""


class ReleaseRetryPredecessorTests(unittest.TestCase):
    def setUp(self):
        from gateway.api_contract import parse_request

        self.request = parse_request(REQUEST_BODY)
        self.key = release_workflow_idempotency_key(self.request.repository, self.request.params)
        self.digest = request_digest(REQUEST_BODY)
        self.issue = {"number": 15167, "state": "closed", "body": REQUEST_BODY}
        self.evidence = {
            "idempotency_key": self.key,
            "tag_name": "v1.0.9",
            "target_sha": "4f3b7fad6e5a3d1ce0d53601d7e7d2ce0ef3b059",
            "workflow_path": ".github/workflows/release-distribution.yml",
            "artifact_name": "bootstrap-1.0.9-distribution",
            "artifact_inventory_complete": True,
            "usable_artifact_count": 0,
            "expired_artifact_count": 0,
            "tag_message_matches": True,
            "tag_target_sha": "4f3b7fad6e5a3d1ce0d53601d7e7d2ce0ef3b059",
            "tag_ref_sha": "96df3df032eddec077d467b4d20da6fdbce95c67",
            "workflow_matches": True,
            "workflow_id": 455985559,
            "run_count": 1,
            "failed_run_id": 51736176345,
            "failed_run_event": "push",
            "failed_run_status": "completed",
            "failed_run_conclusion": "failure",
            "failed_run_ref": "refs/tags/v1.0.9",
            "failed_run_head_sha": "4f3b7fad6e5a3d1ce0d53601d7e7d2ce0ef3b059",
            "artifact_count": 0,
            "release_count": 0,
            "draft_count": 0,
        }
        self.receipt = {
            "schema_version": 1,
            "issue_number": 15167,
            "request_id": self.request.request_id,
            "request_digest": self.digest,
            "repository": self.request.repository,
            "operation": self.request.operation,
            "diagnosis_status": "resolved",
            "reason_code": SAFE_RETRY_REASON,
            "resolution": SAFE_RETRY_RESOLUTION,
            "retry_authorized": True,
            "close_reason": "not_planned",
            "evidence_complete": True,
            "missing_evidence": [],
            "evidence": self.evidence,
            "reconciliation_key": "safe-release-retry-receipt",
        }
        self.comments = [{
            "id": 8057990000,
            "user": {"login": "github-actions[bot]"},
            "created_at": "2026-12-25T06:10:00Z",
            "body": "gateway-reconciliation:v1\n" + json.dumps(self.receipt),
        }]

    def verify(self, issue=None, comments=None, key=None):
        current_comments = comments
        if current_comments is None:
            current_comments = [{
                "id": 8057990000,
                "user": {"login": "github-actions[bot]"},
                "created_at": "2026-12-25T06:10:00Z",
                "body": "gateway-reconciliation:v1\n" + json.dumps(self.receipt),
            }]
        return verify_release_retry_predecessor(
            issue or self.issue,
            current_comments,
            expected_issue_number=15167,
            expected_repository="mojtaba-arvin/github-repository-bootstrap",
            expected_idempotency_key=self.key if key is None else key,
        )

    def test_latest_trusted_receipt_authorizes_exact_failed_run(self):
        result = self.verify()
        self.assertEqual(result["failed_run_id"], 51736176345)
        self.assertEqual(result["idempotency_key"], self.key)
        self.assertEqual(result["tag_ref_sha"], self.evidence["tag_ref_sha"])

    def test_latest_receipt_must_be_safe_even_if_an_older_receipt_was_safe(self):
        older = dict(self.receipt, retry_authorized=True)
        latest = dict(self.receipt, retry_authorized=False, resolution="terminal_unresolved_no_replay")
        comments = [
            {"user": {"login": "github-actions[bot]"}, "created_at": "2026-12-25T06:09:00Z",
             "body": "gateway-reconciliation:v1\n" + json.dumps(older)},
            {"user": {"login": "github-actions[bot]"}, "created_at": "2026-12-25T06:11:00Z",
             "body": "gateway-reconciliation:v1\n" + json.dumps(latest)},
        ]
        with self.assertRaises(ReleaseRetryValidationError):
            self.verify(comments=comments)

    def test_untrusted_reconciliation_comment_cannot_authorize_retry(self):
        comments = [{
            "user": {"login": "someone-else"},
            "created_at": "2026-12-25T06:10:00Z",
            "body": "gateway-reconciliation:v1\n" + json.dumps(self.receipt),
        }]
        with self.assertRaises(ReleaseRetryValidationError):
            self.verify(comments=comments)


    def test_one_exact_expired_artifact_is_safe_but_usable_artifact_is_not(self):
        self.evidence.update({
            "artifact_count": 1,
            "expired_artifact_count": 1,
            "usable_artifact_count": 0,
        })
        result = self.verify()
        self.assertEqual(result["artifact_count"], 1)
        self.evidence["expired_artifact_count"] = 0
        self.evidence["usable_artifact_count"] = 1
        with self.assertRaises(ReleaseRetryValidationError):
            self.verify()

    def test_successful_tag_push_artifact_can_be_reused_after_no_mutation_failure(self):
        self.evidence.update({
            "retry_mode": "reuse_successful_artifact",
            "failed_run_conclusion": "success",
            "failed_run_head_branch": "v1.0.9",
            "artifact_count": 1,
            "expired_artifact_count": 0,
            "usable_artifact_count": 1,
            "artifact_id": 900,
            "artifact_size_in_bytes": 2048,
            "mutation_mode": "no_target_mutations",
            "mutation_count": 0,
            "mutation_evidence_sha256": "a" * 64,
            "predecessor_terminal_status": "failed",
            "predecessor_error_category": "EXECUTOR_REJECTED",
            "predecessor_executor_outcome": "failure",
            "predecessor_stage": "execution",
            "predecessor_retryable": False,
        })
        result = self.verify()
        self.assertTrue(result["reuse_successful_artifact"])
        self.assertEqual(result["artifact_id"], 900)
        self.assertEqual(result["artifact_size_in_bytes"], 2048)

    def test_successful_artifact_reuse_rejects_any_predecessor_mutation(self):
        self.evidence.update({
            "retry_mode": "reuse_successful_artifact",
            "failed_run_conclusion": "success",
            "failed_run_head_branch": "v1.0.9",
            "artifact_count": 1,
            "expired_artifact_count": 0,
            "usable_artifact_count": 1,
            "artifact_id": 900,
            "artifact_size_in_bytes": 2048,
            "mutation_mode": "no_target_mutations",
            "mutation_count": 1,
            "mutation_evidence_sha256": "a" * 64,
        })
        with self.assertRaises(ReleaseRetryValidationError):
            self.verify()

    def test_cancelled_tag_push_is_an_allowed_terminal_predecessor(self):
        self.evidence["failed_run_conclusion"] = "cancelled"
        result = self.verify()
        self.assertEqual(result["failed_run_id"], 51736176345)

    def test_artifact_or_release_blocks_retry(self):
        self.evidence["artifact_count"] = 1
        with self.assertRaises(ReleaseRetryValidationError):
            self.verify()

    def test_semantic_idempotency_key_must_match(self):
        with self.assertRaises(ReleaseRetryValidationError):
            self.verify(key="release-workflow-v1:" + "0" * 64)

    def test_predecessor_must_be_closed_and_not_itself_a_retry(self):
        with self.assertRaises(ReleaseRetryValidationError):
            self.verify(issue={**self.issue, "state": "open"})
        payload = json.loads(REQUEST_BODY.split("\n", 1)[1])
        payload["params"]["retry_of_issue_number"] = 15166
        chained = {**self.issue, "body": "gateway-request:v1\n" + json.dumps(payload)}
        with self.assertRaises(ReleaseRetryValidationError):
            self.verify(issue=chained)


if __name__ == "__main__":
    unittest.main()
