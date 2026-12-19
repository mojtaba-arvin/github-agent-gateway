from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch


SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "github-repository-bootstrap"
    / "pending_actions.py"
)
SPEC = importlib.util.spec_from_file_location("pending_actions_under_test", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
pending_actions = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pending_actions)


class PendingActionsStateIssueTests(unittest.TestCase):
    def _canonical_issue(self, number: int, body: str | None = None) -> dict:
        if body is None:
            body = self.body
        return {
            "number": number,
            "title": pending_actions.STATE_ISSUE_TITLE,
            "body": body,
            "state": "OPEN",
            "labels": {"nodes": [{"name": pending_actions.STATE_LABEL}]},
        }

    def setUp(self):
        self.snapshot = {
            "schema_version": 2,
            "repository": "example/project",
            "generated_at": "2026-12-19T00:00:00Z",
            "coverage": {"branches": True, "issues": True, "pull_requests": True},
            "open_pull_requests": [],
            "active_issues": [],
        }
        self.body = (
            pending_actions.STATE_MARKER
            + "\n"
            + __import__("json").dumps(
                self.snapshot, ensure_ascii=False, separators=(",", ":"), sort_keys=True
            )
            + "\n"
        )

    def test_closed_ordinary_issue_mentioning_marker_does_not_collide_with_canonical_state(self):
        canonical = self._canonical_issue(5607)
        ordinary_closed_issue = {
            "number": 9849,
            "title": "fix(cleanup): ignore machine-maintained branch index during preflight",
            "body": (
                "This engineering issue documents the reserved marker "
                + pending_actions.STATE_MARKER
                + " as plain text."
            ),
            "state": "CLOSED",
            "labels": {"nodes": []},
        }
        read_back = {
            "number": 5607,
            "title": pending_actions.STATE_ISSUE_TITLE,
            "body": self.body,
            "state": "open",
            "labels": [{"name": pending_actions.STATE_LABEL}],
        }
        with (
            patch.object(pending_actions, "ensure_state_label") as ensure_label,
            patch.object(pending_actions, "request_json", return_value=read_back) as request,
        ):
            result = pending_actions.publish_snapshot(
                "example/project", "token", self.snapshot,
                [canonical, ordinary_closed_issue],
            )
        self.assertEqual(result, 5607)
        ensure_label.assert_called_once_with("example/project", "token")
        request.assert_called_once_with(
            "GET", "https://api.github.com/repos/example/project/issues/5607", "token"
        )

    def test_two_canonical_state_records_fail_closed_and_name_both_issues(self):
        first = self._canonical_issue(5607)
        second = self._canonical_issue(9849)
        with (
            patch.object(pending_actions, "ensure_state_label") as ensure_label,
            patch.object(pending_actions, "request_json") as request,
        ):
            with self.assertRaises(pending_actions.SnapshotError) as caught:
                pending_actions.publish_snapshot(
                    "example/project", "token", self.snapshot, [first, second]
                )
        self.assertIn("#5607", str(caught.exception))
        self.assertIn("#9849", str(caught.exception))
        ensure_label.assert_not_called()
        request.assert_not_called()

    def test_reserved_title_without_machine_label_is_not_overwritten_or_duplicated(self):
        malformed = self._canonical_issue(5607)
        malformed["labels"] = {"nodes": []}
        with patch.object(pending_actions, "ensure_state_label") as ensure_label:
            with self.assertRaisesRegex(pending_actions.SnapshotError, "#5607"):
                pending_actions.publish_snapshot(
                    "example/project", "token", self.snapshot, [malformed]
                )
        ensure_label.assert_not_called()


if __name__ == "__main__":
    unittest.main()
