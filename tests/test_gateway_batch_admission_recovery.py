from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from gateway.batch_lifecycle import create_batch_state, render_batch_state
from gateway.batch_request import build_batch_body
from scripts.recover_gateway_batch_admissions import (
    BATCH_MARKER,
    find_unadmitted_issues,
    has_trusted_state,
)


BATCH_ID = "gateway-batch-20261227-abcd1234"
GATEWAY_SHA = "a" * 40


def batch_body(batch_id: str = BATCH_ID) -> str:
    return build_batch_body({
        "schema_version": 1,
        "batch_id": batch_id,
        "created_at": "2026-12-27T06:00:00Z",
        "subrequests": [{
            "request": {
                "schema_version": 1,
                "request_id": batch_id + "-001",
                "operation": "rest.repository.metadata.get",
                "target": {"repository": "owner/public-repo"},
                "params": {},
            },
            "idempotency_key": batch_id + ":001",
        }],
    })


def issue(number: int = 17708, *, labeled: bool = True, body: str | None = None) -> dict:
    return {
        "number": number,
        "body": batch_body() if body is None else body,
        "labels": {"nodes": [{"name": "gateway-batch"}] if labeled else []},
    }


def state_comment(current_issue: dict | None = None, *, batch_id: str = BATCH_ID, author: str = "github-actions[bot]") -> dict:
    current_issue = issue() if current_issue is None else current_issue
    state = create_batch_state(
        __import__("gateway.batch_request", fromlist=["parse_batch_body"]).parse_batch_body(batch_body(batch_id)),
        issue_number=current_issue["number"],
        gateway_sha=GATEWAY_SHA,
        admitted_at="2026-12-27T07:00:00Z",
    )
    return {"user": {"login": author}, "body": render_batch_state(state)}


class BatchAdmissionRecoveryTests(unittest.TestCase):
    def test_scheduled_batch_queue_recovers_unadmitted_issues_before_dispatch(self):
        root = Path(__file__).resolve().parents[1]
        queue = (root / ".github" / "workflows" / "gateway-inbox-batch-queue.yml").read_text(encoding="utf-8")
        manual_recovery = (root / ".github" / "workflows" / "gateway-inbox-batch-admission-recovery.yml").read_text(encoding="utf-8")

        self.assertIn('cron: "*/5 * * * *"', queue)
        self.assertIn("group: gateway-inbox-state-reconciliation", queue)
        self.assertIn("queue: max", queue)
        self.assertIn("cancel-in-progress: false", queue)
        self.assertIn("GATEWAY_APP_TOKEN:", queue)
        self.assertIn("continue-on-error: true", queue)
        self.assertIn("timeout-minutes: 5", queue)
        recovery_step = queue.index("run: python scripts/recover_gateway_batch_admissions.py")
        dispatch_step = queue.index("run: python scripts/process_gateway_batch_queue.py")
        self.assertLess(recovery_step, dispatch_step)
        self.assertIn("workflow_dispatch:", manual_recovery)
        self.assertNotIn('cron: "*/5 * * * *"', manual_recovery)

    def test_recovery_script_imports_gateway_from_an_unrelated_working_directory(self):
        script = Path(__file__).resolve().parents[1] / "scripts" / "recover_gateway_batch_admissions.py"
        with tempfile.TemporaryDirectory() as working_directory:
            environment = dict(os.environ)
            for name in ("PYTHONPATH", "GH_TOKEN", "GITHUB_REPOSITORY", "GATEWAY_APP_TOKEN"):
                environment.pop(name, None)
            completed = subprocess.run(
                [sys.executable, str(script)],
                cwd=working_directory,
                env=environment,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("Gateway batch admission recovery context is incomplete", completed.stderr)
        self.assertNotIn("ModuleNotFoundError", completed.stderr)

    def test_labeled_issue_without_state_is_recovered(self):
        candidate = issue(labeled=True)
        with patch("scripts.recover_gateway_batch_admissions.list_comments", return_value=[]) as comments:
            pending = find_unadmitted_issues("token", "owner/gateway", [candidate])
        comments.assert_called_once_with("token", "owner/gateway", candidate["number"])
        self.assertEqual(pending, [candidate])

    def test_unlabeled_issue_without_state_is_also_recovered(self):
        candidate = issue(labeled=False)
        with patch("scripts.recover_gateway_batch_admissions.list_comments", return_value=[]):
            pending = find_unadmitted_issues("token", "owner/gateway", [candidate])
        self.assertEqual(pending, [candidate])

    def test_unlabeled_issue_with_state_is_recovered_to_restore_discovery_label(self):
        candidate = issue(labeled=False)
        marker = state_comment(candidate)
        with patch("scripts.recover_gateway_batch_admissions.list_comments", return_value=[marker]):
            pending = find_unadmitted_issues("token", "owner/gateway", [candidate])
        self.assertEqual(pending, [candidate])

    def test_matching_trusted_state_skips_recovery(self):
        candidate = issue(labeled=True)
        marker = state_comment(candidate)
        self.assertTrue(has_trusted_state(candidate, [marker]))
        with patch("scripts.recover_gateway_batch_admissions.list_comments", return_value=[marker]):
            pending = find_unadmitted_issues("token", "owner/gateway", [candidate])
        self.assertEqual(pending, [])

    def test_untrusted_marker_does_not_count_as_durable_admission(self):
        candidate = issue(labeled=True)
        marker = state_comment(candidate, author="untrusted-user")
        self.assertFalse(has_trusted_state(candidate, [marker]))
        with patch("scripts.recover_gateway_batch_admissions.list_comments", return_value=[marker]):
            pending = find_unadmitted_issues("token", "owner/gateway", [candidate])
        self.assertEqual(pending, [candidate])

    def test_multiple_matching_trusted_markers_are_valid_append_only_history(self):
        candidate = issue()
        comments = [
            state_comment(candidate, author="github-actions[bot]"),
            state_comment(candidate, author="mojtaba-repository-automation[bot]"),
        ]
        self.assertTrue(has_trusted_state(candidate, comments))

    def test_mismatched_trusted_issue_identity_fails_closed(self):
        candidate = issue(number=17708)
        marker = state_comment(issue(number=999))
        with self.assertRaisesRegex(RuntimeError, "identity does not match"):
            has_trusted_state(candidate, [marker])

    def test_mismatched_trusted_manifest_digest_fails_closed(self):
        candidate = issue()
        marker = state_comment(candidate, batch_id="gateway-batch-20261227-eeee9999")
        with self.assertRaisesRegex(RuntimeError, "identity does not match"):
            has_trusted_state(candidate, [marker])

    def test_malformed_trusted_marker_fails_closed(self):
        candidate = issue()
        marker = {
            "user": {"login": "github-actions[bot]"},
            "body": "gateway-batch-state:v1\nnot-json",
        }
        with self.assertRaisesRegex(RuntimeError, "malformed"):
            has_trusted_state(candidate, [marker])

    def test_non_batch_issue_is_not_treated_as_recovery_candidate(self):
        candidate = {"number": 123, "body": "ordinary issue body", "labels": [{"name": "gateway-batch"}]}
        with patch("scripts.recover_gateway_batch_admissions.list_comments") as comments:
            pending = find_unadmitted_issues("token", "owner/gateway", [candidate])
        comments.assert_not_called()
        self.assertEqual(pending, [])

    def test_malformed_batch_envelope_fails_closed(self):
        candidate = issue(body=BATCH_MARKER + "\n{}")
        with self.assertRaises(Exception):
            has_trusted_state(candidate, [])


if __name__ == "__main__":
    unittest.main()
