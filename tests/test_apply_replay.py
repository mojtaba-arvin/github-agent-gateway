from __future__ import annotations

import json
import unittest
from unittest.mock import Mock

from scripts.check_apply_replay import check_replay, has_queue_admission
from gateway.api_contract import workflow_dispatch_idempotency_key


KEY = "template-update-v1:" + "a" * 64


def bot_comment(body: str) -> dict:
    return {"body": body, "user": {"login": "github-actions[bot]"}}


def result_comment(request_id: str, category: str, executor_outcome: str | None = None) -> dict:
    lines = [
        "gateway-result:v1",
        "",
        f"Request: {request_id}",
        "Status: failed",
        "Workflow run: https://github.com/owner/gateway/actions/runs/123",
        f"Error category: {category}",
    ]
    if executor_outcome is not None:
        lines.append(f"Executor outcome: {executor_outcome}")
    return bot_comment("\n".join(lines))


def request(number: int, request_id: str) -> dict:
    return {
        "number": number,
        "body": (
            "gateway-request:v1\n"
            + json.dumps({
                "schema_version": 1,
                "request_id": request_id,
                "operation": "bootstrap.adoption",
                "target": {"repository": "owner/target"},
                "params": {"operation": "template_update_apply", "idempotency_key": KEY},
            })
        ),
    }


class ApplyReplayGuardTests(unittest.TestCase):
    def test_preview_rejected_request_does_not_consume_idempotency_key(self):
        issues = [request(10, "rejected-preview"), request(20, "new-request")]
        comments = Mock(return_value=[bot_comment("gateway-preview:v1\n\nStatus: REJECTED\ncode: DUPLICATE_REQUEST_ID")])
        check_replay(issues, 20, KEY, "owner/gateway", comments)
        comments.assert_called_once_with("owner/gateway", 10)

    def test_preview_ready_without_queue_admission_does_not_consume_key(self):
        issues = [request(10, "preview-ready"), request(20, "new-request")]
        comments = Mock(return_value=[bot_comment("gateway-preview:v1\n\nStatus: READY\nplan_digest: " + "c" * 64)])
        check_replay(issues, 20, KEY, "owner/gateway", comments)
        comments.assert_called_once_with("owner/gateway", 10)

    def test_queue_admitted_request_consumes_idempotency_key(self):
        issues = [request(10, "queued-request"), request(20, "new-request")]
        marker = {
            "status": "dispatching",
            "request_id": "queued-request",
            "idempotency_key": KEY,
        }
        comments = Mock(return_value=[bot_comment("gateway-queue:v1\n" + json.dumps(marker))])
        with self.assertRaisesRegex(RuntimeError, "BOOTSTRAP_APPLY_REPLAY_REJECTED"):
            check_replay(issues, 20, KEY, "owner/gateway", comments)

    def test_terminal_result_consumes_key_even_without_queue_marker(self):
        issues = [request(10, "finished-request"), request(20, "new-request")]
        comments = Mock(return_value=[result_comment("finished-request", "EXECUTOR_FAILURE_UNCLASSIFIED", "failure")])
        with self.assertRaisesRegex(RuntimeError, "BOOTSTRAP_APPLY_REPLAY_REJECTED"):
            check_replay(issues, 20, KEY, "owner/gateway", comments)

    def test_verified_pre_executor_failure_releases_admitted_key(self):
        comments = [
            bot_comment("gateway-queue:v1\n" + json.dumps({"request_id": "pre-executor"})),
            result_comment("pre-executor", "PRE_EXECUTION_FAILURE", "skipped"),
        ]
        self.assertFalse(has_queue_admission(comments, "pre-executor"))

    def test_legacy_pre_executor_failure_requires_exact_run_evidence(self):
        comments = [result_comment("legacy-pre-executor", "PRE_EXECUTION_FAILURE")]
        jobs = Mock(return_value=[
            {
                "name": "apply (10, legacy-pre-executor, digest / execute",
                "status": "completed",
                "conclusion": "failure",
                "steps": [{
                    "name": "Execute only the registered GitHub API operation",
                    "status": "completed",
                    "conclusion": "skipped",
                }],
            },
            {
                "name": "apply (10, legacy-pre-executor, digest / privacy-cleanup)",
                "status": "completed",
                "conclusion": "skipped",
                "steps": [],
            },
        ])
        self.assertFalse(has_queue_admission(
            comments, "legacy-pre-executor", 10, "owner/gateway", jobs
        ))
        jobs.assert_called_once_with("owner/gateway", 123)

    def test_legacy_pre_executor_failure_with_executor_not_skipped_fails_closed(self):
        comments = [result_comment("executor-ran", "PRE_EXECUTION_FAILURE")]
        jobs = Mock(return_value=[{
            "name": "apply (10, executor-ran, digest / execute",
            "status": "completed",
            "conclusion": "failure",
            "steps": [{
                "name": "Execute only the registered GitHub API operation",
                "status": "completed",
                "conclusion": "failure",
            }],
        }])
        with self.assertRaisesRegex(RuntimeError, "does not prove the executor was skipped"):
            has_queue_admission(comments, "executor-ran", 10, "owner/gateway", jobs)

    def test_legacy_pre_executor_failure_without_run_evidence_fails_closed(self):
        comments = [result_comment("legacy-unknown", "PRE_EXECUTION_FAILURE")]
        with self.assertRaisesRegex(RuntimeError, "does not prove the executor was skipped"):
            has_queue_admission(comments, "legacy-unknown")

    def test_executor_failure_keeps_key_consumed(self):
        comments = [result_comment("executor-failed", "EXECUTOR_FAILURE_UNCLASSIFIED", "failure")]
        self.assertTrue(has_queue_admission(comments, "executor-failed"))

    def test_post_execution_publication_failure_keeps_key_consumed(self):
        comments = [result_comment("post-execution", "POST_EXECUTION_FAILURE", "success")]
        self.assertTrue(has_queue_admission(comments, "post-execution"))

    def test_terminal_success_keeps_key_consumed(self):
        body = (
            "gateway-result:v1\n\nRequest: successful\nStatus: ok\n"
            "Workflow run: https://github.com/owner/gateway/actions/runs/123"
        )
        self.assertTrue(has_queue_admission([bot_comment(body)], "successful"))

    def test_malformed_queue_marker_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, "malformed queue admission marker"):
            has_queue_admission([bot_comment("gateway-queue:v1\nnot-json")], "request-1")

    def test_queue_marker_for_different_request_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, "does not match"):
            has_queue_admission(
                [bot_comment("gateway-queue:v1\n" + json.dumps({"request_id": "other"}))],
                "request-1",
            )

    def test_missing_lifecycle_marker_author_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, "author is missing"):
            has_queue_admission([{"body": "gateway-queue:v1\n{}"}], "request-1")

    def test_human_authored_lifecycle_lookalikes_do_not_consume_key(self):
        comments = [
            {"body": "gateway-queue:v1\n" + json.dumps({"request_id": "request-1"}),
             "user": {"login": "untrusted-user"}},
            {"body": "gateway-result:v1\n\nRequest: request-1\nStatus: ok",
             "user": {"login": "untrusted-user"}},
        ]
        self.assertFalse(has_queue_admission(comments, "request-1"))

    def test_comment_lookup_failure_fails_closed(self):
        issues = [request(10, "unknown-state"), request(20, "new-request")]
        def fail(_repository, _number):
            raise RuntimeError("comments unavailable")
        with self.assertRaisesRegex(RuntimeError, "comments unavailable"):
            check_replay(issues, 20, KEY, "owner/gateway", fail)

    def test_unrelated_requests_and_pull_requests_are_ignored(self):
        unrelated = request(10, "unrelated")
        unrelated["body"] = unrelated["body"].replace(KEY, "template-update-v1:" + "b" * 64)
        pull_request = request(11, "pr-body")
        pull_request["pull_request"] = {"url": "https://api.github.com/repos/owner/gateway/pulls/11"}
        comments = Mock(return_value=[])
        check_replay([unrelated, pull_request, request(20, "new-request")], 20, KEY, "owner/gateway", comments)
        comments.assert_not_called()


class WorkflowDispatchIdempotencyDuplicateTests(unittest.TestCase):
    def test_same_dispatch_idempotency_key_is_rejected(self):
        from scripts.check_duplicate_request import validate_duplicate_request, DuplicateValidationError
        response = {"data": {
            "repository": {"issue": {"comments": {"nodes": [], "pageInfo": {"hasPreviousPage": False}}}},
            "requestMatches": {"issueCount": 0, "nodes": []},
            "idempotencyMatches": {"issueCount": 1, "nodes": [{
                "number": 99, "body": "gateway-request:v1\n" + json.dumps({
                    "schema_version": 1, "request_id": "older-request", "operation": "workflow.dispatch",
                    "target": {"repository": "owner/target"},
                    "params": {"workflow": "ci.yml", "ref": "main", "inputs": {},
                               "request_id_input": "gateway_request_id", "idempotency_key": "same-dispatch-key-001"},
                }),
            }]}, "rateLimit": {"cost": 1, "remaining": 4999}}}
        with self.assertRaises(DuplicateValidationError) as raised:
            validate_duplicate_request(response, current_issue=100, request_id="new-request",
                idempotency_key=workflow_dispatch_idempotency_key({
                    "operation": "workflow.dispatch", "target": {"repository": "owner/target"},
                    "params": {"workflow": "ci.yml", "ref": "main", "inputs": {},
                               "request_id_input": "gateway_request_id", "idempotency_key": "same-dispatch-key-001"},
                }), operation="workflow.dispatch")
        self.assertEqual(raised.exception.code, "DUPLICATE_IDEMPOTENCY_KEY")


if __name__ == "__main__":
    unittest.main()
