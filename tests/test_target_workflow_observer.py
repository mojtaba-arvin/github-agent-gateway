from __future__ import annotations

import hashlib
import json
import os
import unittest
from unittest.mock import patch

from scripts import observe_target_workflows as observer


GATEWAY = "mojtaba-arvin/github-agent-gateway"
TARGET = "mojtaba-arvin/agent-native"
REQUEST_ID = "target-observer-test-01"
BODY = "gateway-request:v1\\n" + json.dumps({
    "schema_version": 1,
    "request_id": REQUEST_ID,
    "operation": "workflow.dispatch",
    "target": {"repository": TARGET},
    "params": {},
}, separators=(",", ":"))
DIGEST = hashlib.sha256(BODY.encode()).hexdigest()


def fixture():
    issue = {"number": 7, "body": BODY, "user": {"id": 6056661, "login": "mojtaba-arvin", "type": "User"}}
    marker = {
        "schema_version": 1, "request_id": REQUEST_ID, "request_digest": DIGEST,
        "actor_id": 6056661, "repository": TARGET, "workflow_id": 88,
        "workflow_path": ".github/workflows/ci.yml", "run_id": 123,
        "run_url": f"https://github.com/{TARGET}/actions/runs/123",
        "head_sha": "a" * 40, "head_branch": "main", "target_ref": "main",
        "status": "target_running", "observed_at": "2026-12-11T10:00:00Z",
    }
    comment = {"id": 99, "user": {"id": observer.BOT_ID, "login": observer.BOT_LOGIN},
               "body": observer.MARKER + "\\n" + json.dumps(marker)}
    return issue, comment, marker


class TargetMarkerValidationTests(unittest.TestCase):
    def test_accepts_exact_gateway_authored_marker_and_body_digest(self):
        issue, comment, marker = fixture()
        validated = observer.validate_marker(issue, comment, GATEWAY)
        self.assertEqual(validated["request_id"], REQUEST_ID)
        self.assertEqual(validated["repository"], TARGET)
        self.assertEqual(validated["run_id"], 123)
        self.assertEqual(validated["comment_id"], 99)

    def test_rejects_marker_with_wrong_body_digest_or_actor(self):
        issue, comment, marker = fixture()
        marker["request_digest"] = "0" * 64
        comment["body"] = observer.MARKER + "\\n" + json.dumps(marker)
        self.assertIsNone(observer.validate_marker(issue, comment, GATEWAY))
        issue, comment, marker = fixture()
        issue["user"]["id"] = 42
        self.assertIsNone(observer.validate_marker(issue, comment, GATEWAY))

    def test_rejects_foreign_or_noncanonical_run_urls(self):
        issue, comment, marker = fixture()
        marker["run_url"] = "https://github.com/other-org/other-repo/actions/runs/123"
        comment["body"] = observer.MARKER + "\\n" + json.dumps(marker)
        self.assertIsNone(observer.validate_marker(issue, comment, GATEWAY))

    def test_rejects_non_gateway_comment_author(self):
        issue, comment, marker = fixture()
        comment["user"] = {"id": 123, "login": "untrusted-user"}
        self.assertIsNone(observer.validate_marker(issue, comment, GATEWAY))


class TargetRunObservationTests(unittest.TestCase):
    def setUp(self):
        self.issue, self.comment, self.marker = fixture()
        self.record = observer.validate_marker(self.issue, self.comment, GATEWAY)

    @patch("scripts.observe_target_workflows.request")
    def test_target_success_requires_exact_run_identity(self, request):
        request.return_value = ({
            "id": 123, "repository": {"full_name": TARGET}, "workflow_id": 88,
            "path": ".github/workflows/ci.yml@refs/heads/main", "head_sha": "a" * 40,
            "head_branch": "main", "html_url": self.record["run_url"],
            "event": "workflow_dispatch", "display_title": f"CI / {REQUEST_ID}",
            "status": "completed", "conclusion": "success",
        }, {})
        status, summary, conclusion = observer.target_state("target-token", self.record)
        self.assertEqual(status, "target_succeeded")
        self.assertEqual(conclusion, "success")

    @patch("scripts.observe_target_workflows.request")
    def test_target_failure_and_cancellation_are_distinct(self, request):
        base = {
            "id": 123, "repository": {"full_name": TARGET}, "workflow_id": 88,
            "path": ".github/workflows/ci.yml@refs/heads/main", "head_sha": "a" * 40,
            "head_branch": "main", "html_url": self.record["run_url"],
            "event": "workflow_dispatch", "display_title": f"CI / {REQUEST_ID}",
            "status": "completed", "conclusion": "failure",
        }
        request.return_value = (base, {})
        self.assertEqual(observer.target_state("target-token", self.record)[0], "target_failed")
        base["conclusion"] = "cancelled"
        request.return_value = (base, {})
        self.assertEqual(observer.target_state("target-token", self.record)[0], "target_cancelled")

    @patch("scripts.observe_target_workflows.request")
    def test_missing_target_run_is_unavailable_without_retry(self, request):
        request.side_effect = observer.APIError(404)
        status, summary, conclusion = observer.target_state("target-token", self.record)
        self.assertEqual(status, "target_unavailable")
        self.assertIn("not currently visible", summary)
        self.assertIsNone(conclusion)

    @patch("scripts.observe_target_workflows.request")
    def test_foreign_target_run_is_not_accepted(self, request):
        request.return_value = ({
            "id": 123, "repository": {"full_name": "other-org/other-repo"},
            "workflow_id": 88, "path": ".github/workflows/ci.yml@refs/heads/main",
            "head_sha": "a" * 40, "head_branch": "main", "html_url": self.record["run_url"],
            "event": "workflow_dispatch", "display_title": f"CI / {REQUEST_ID}",
            "status": "completed", "conclusion": "success",
        }, {})
        self.assertEqual(observer.target_state("target-token", self.record)[0], "target_unavailable")


if __name__ == "__main__":
    unittest.main()
