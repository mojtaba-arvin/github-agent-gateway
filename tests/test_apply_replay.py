from __future__ import annotations

import json
import unittest
from unittest.mock import Mock

from scripts.check_apply_replay import check_replay, has_queue_admission


KEY = "template-update-v1:" + "a" * 64


def bot_comment(body: str) -> dict:
    return {"body": body, "user": {"login": "github-actions[bot]"}}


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
        comments = Mock(return_value=[bot_comment("gateway-result:v1\n\nRequest: finished-request\nStatus: failed")])
        with self.assertRaisesRegex(RuntimeError, "BOOTSTRAP_APPLY_REPLAY_REJECTED"):
            check_replay(issues, 20, KEY, "owner/gateway", comments)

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
            has_queue_admission([{"body": "gateway-queue:v1\\n{}"}], "request-1")

    def test_human_authored_lifecycle_lookalikes_do_not_consume_key(self):
        comments = [
            {"body": "gateway-queue:v1\\n" + json.dumps({"request_id": "request-1"}),
             "user": {"login": "untrusted-user"}},
            {"body": "gateway-result:v1\\n\\nRequest: request-1\\nStatus: ok",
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


if __name__ == "__main__":
    unittest.main()
