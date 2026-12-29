from __future__ import annotations

import unittest
from unittest.mock import patch

from gateway.batch_admission import (
    BatchAdmissionError,
    TRUSTED_STATE_AUTHORS,
    admit_batch_issue,
)
from gateway.batch_lifecycle import create_batch_state, render_batch_state
from gateway.batch_request import build_batch_body, parse_batch_body


BATCH_ID = "gateway-batch-20261227-abcd1234"
GATEWAY_SHA = "a" * 40


def make_batch():
    body = build_batch_body({
        "schema_version": 1,
        "batch_id": BATCH_ID,
        "created_at": "2026-12-27T06:00:00Z",
        "subrequests": [{
            "request": {
                "schema_version": 1,
                "request_id": BATCH_ID + "-001",
                "operation": "rest.repository.metadata.get",
                "target": {"repository": "owner/public-repo"},
                "params": {},
            },
            "idempotency_key": BATCH_ID + ":001",
        }],
    })
    return parse_batch_body(body)


def issue():
    return {
        "number": 17708,
        "state": "open",
        "created_at": "2026-12-27T07:00:00Z",
        "body": "gateway-batch:v1\n{}",
        "user": {"id": 6056661, "login": "mojtaba-arvin"},
    }


def state_marker():
    return render_batch_state(create_batch_state(
        make_batch(), issue_number=17708, gateway_sha=GATEWAY_SHA,
        admitted_at="2026-12-27T07:00:00Z",
    ))


class BatchAdmissionTests(unittest.TestCase):
    def call(self, current_issue=None, comments=None):
        with patch(
            "gateway.batch_admission.check_batch_target_visibility",
            return_value=make_batch(),
        ) as preflight:
            result = admit_batch_issue(
                issue() if current_issue is None else current_issue,
                policy={"trusted_actor_ids": [6056661]},
                public_installation_repositories=["owner/public-repo"],
                gateway_repository="owner/gateway",
                app_token="installation-token",
                gateway_sha=GATEWAY_SHA,
                existing_comments=[] if comments is None else comments,
                admission_run_id=12345,
                admission_run_attempt=1,
                admission_workflow_ref=(
                    "mojtaba-arvin/github-agent-gateway/"
                    ".github/workflows/gateway-inbox-batch-admission.yml@refs/heads/main"
                ),
            )
        preflight.assert_called_once()
        return result

    def test_new_valid_issue_gets_one_initial_state_marker(self):
        result = self.call()
        self.assertTrue(result.state_created)
        self.assertEqual(result.state["issue_number"], 17708)
        self.assertEqual(result.state["batch_id"], BATCH_ID)
        self.assertEqual(result.state["admission_run_id"], 12345)
        self.assertEqual(result.state["admission_run_attempt"], 1)
        self.assertIn("gateway-inbox-batch-admission.yml@refs/heads/main", result.state["admission_workflow_ref"])
        self.assertTrue(result.state_marker.startswith("gateway-batch-state:v1\n"))

    def test_exact_existing_state_is_reused_idempotently(self):
        marker = state_marker()
        result = self.call(comments=[{
            "user": {"login": "github-actions[bot]"},
            "body": marker,
        }])
        self.assertFalse(result.state_created)
        self.assertEqual(result.state_marker, marker)

    def test_untrusted_marker_comment_is_not_treated_as_state(self):
        result = self.call(comments=[{
            "user": {"login": "untrusted-user"},
            "body": state_marker(),
        }])
        self.assertTrue(result.state_created)

    def test_existing_state_for_different_issue_manifest_fails_closed(self):
        other = render_batch_state(create_batch_state(
            make_batch(), issue_number=999, gateway_sha=GATEWAY_SHA,
            admitted_at="2026-12-27T07:00:00Z",
        ))
        with self.assertRaisesRegex(BatchAdmissionError, "does not match"):
            self.call(comments=[{
                "user": {"login": "github-actions[bot]"},
                "body": other,
            }])

    def test_multiple_trusted_state_markers_are_append_only_history(self):
        marker = state_marker()
        comments = [
            {"user": {"login": "github-actions[bot]"}, "body": marker},
            {"user": {"login": "mojtaba-repository-automation[bot]"}, "body": marker},
        ]
        result = self.call(comments=comments)
        self.assertFalse(result.state_created)
        self.assertEqual(result.state_marker, marker)

    def test_malformed_trusted_state_marker_fails_closed(self):
        with self.assertRaisesRegex(BatchAdmissionError, "malformed"):
            self.call(comments=[{
                "user": {"login": "github-actions[bot]"},
                "body": "gateway-batch-state:v1\nnot-json",
            }])

    def test_closed_issue_and_pull_request_are_rejected(self):
        closed = issue()
        closed["state"] = "closed"
        with self.assertRaisesRegex(BatchAdmissionError, "open GitHub Issue"):
            self.call(current_issue=closed)
        pull_request = issue()
        pull_request["pull_request"] = {"url": "https://api.github.com/repos/owner/repo/pulls/1"}
        with self.assertRaisesRegex(BatchAdmissionError, "open GitHub Issue"):
            self.call(current_issue=pull_request)

    def test_issue_actor_identity_must_be_present(self):
        invalid = issue()
        invalid["user"] = {"login": "mojtaba-arvin"}
        with self.assertRaisesRegex(BatchAdmissionError, "identities are incomplete"):
            self.call(current_issue=invalid)


if __name__ == "__main__":
    unittest.main()
