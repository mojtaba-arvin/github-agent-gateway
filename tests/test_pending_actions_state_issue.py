from __future__ import annotations

import importlib.util
import json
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
            "author": {"login": "github-actions[bot]"},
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
            + json.dumps(self.snapshot, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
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
            "user": {"login": "github-actions[bot]"},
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

    def test_owner_authored_canonical_state_issue_is_migrated_to_bot_owned_record(self):
        legacy = self._canonical_issue(5607)
        legacy["author"] = {"login": "mojtaba-arvin"}
        retired_read_back = {"number": 5607, "state": "closed"}
        created = {"number": 19842}
        read_back = {
            "number": 19842,
            "title": pending_actions.STATE_ISSUE_TITLE,
            "body": self.body,
            "state": "open",
            "user": {"login": "github-actions[bot]"},
            "labels": [{"name": pending_actions.STATE_LABEL}],
        }
        with (
            patch.object(pending_actions, "ensure_state_label") as ensure_label,
            patch.object(
                pending_actions,
                "request_json",
                side_effect=[{}, retired_read_back, created, read_back],
            ) as request,
        ):
            result = pending_actions.publish_snapshot(
                "example/project", "token", self.snapshot, [legacy],
            )

        self.assertEqual(result, 19842)
        ensure_label.assert_called_once_with("example/project", "token")
        self.assertEqual(request.call_args_list[0].args, (
            "PATCH", "https://api.github.com/repos/example/project/issues/5607", "token",
        ))
        self.assertEqual(request.call_args_list[0].kwargs, {})
        self.assertEqual(request.call_args_list[0].args[3], {"state": "closed"})
        self.assertEqual(request.call_args_list[1].args[:3], (
            "GET", "https://api.github.com/repos/example/project/issues/5607", "token",
        ))
        self.assertEqual(request.call_args_list[2].args[:3], (
            "POST", "https://api.github.com/repos/example/project/issues", "token",
        ))
        self.assertEqual(request.call_args_list[2].args[3], {
            "title": pending_actions.STATE_ISSUE_TITLE,
            "body": self.body,
            "labels": [pending_actions.STATE_LABEL],
        })
        self.assertEqual(request.call_args_list[3].args[:3], (
            "GET", "https://api.github.com/repos/example/project/issues/19842", "token",
        ))

    def test_owner_authored_state_issue_migration_fails_closed_if_retirement_is_unconfirmed(self):
        legacy = self._canonical_issue(5607)
        legacy["author"] = {"login": "mojtaba-arvin"}
        with (
            patch.object(pending_actions, "ensure_state_label"),
            patch.object(
                pending_actions,
                "request_json",
                side_effect=[{}, {"number": 5607, "state": "open"}],
            ) as request,
        ):
            with self.assertRaisesRegex(
                pending_actions.SnapshotError, "failed closed-state read-back"
            ):
                pending_actions.publish_snapshot(
                    "example/project", "token", self.snapshot, [legacy],
                )
        self.assertEqual(request.call_count, 2)

    def test_canonical_state_issue_without_author_fails_closed(self):
        legacy = self._canonical_issue(5607)
        legacy.pop("author")
        with (
            patch.object(pending_actions, "ensure_state_label"),
            patch.object(pending_actions, "request_json") as request,
        ):
            with self.assertRaisesRegex(
                pending_actions.SnapshotError, "omitted its author identity"
            ):
                pending_actions.publish_snapshot(
                    "example/project", "token", self.snapshot, [legacy],
                )
        request.assert_not_called()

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
