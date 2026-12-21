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
SPEC = importlib.util.spec_from_file_location("pending_actions_collection", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
pending_actions = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pending_actions)


class PendingActionsCollectionTests(unittest.TestCase):
    def test_collection_reads_open_issues_and_only_referenced_closed_issues(self):
        repository = "example/project"
        open_issue = {
            "number": 77,
            "title": "active task",
            "body": "",
            "state": "OPEN",
            "updatedAt": "2026-12-20T00:00:00Z",
            "assignees": {"nodes": [{"login": "maintainer"}]},
            "labels": {"nodes": []},
        }
        closed_issue = {
            "number": 88,
            "title": "closed task with remaining PR",
            "body": "",
            "state": "CLOSED",
            "updatedAt": "2026-12-19T00:00:00Z",
            "assignees": {"nodes": []},
            "labels": {"nodes": []},
        }
        pull = {
            "number": 10,
            "headRefName": "work/issue-77-execution",
            "headRefOid": "a" * 40,
            "updatedAt": "2026-12-20T01:00:00Z",
            "closingIssuesReferences": {"nodes": [{"number": 88}]},
        }
        ref = {
            "name": "work/issue-77-execution",
            "target": {
                "oid": "a" * 40,
                "committedDate": "2026-12-20T00:30:00Z",
            },
        }
        with (
            patch.object(
                pending_actions,
                "collect_connection",
                side_effect=[
                    ([pull], True),
                    ([open_issue], True),
                    ([ref], True),
                ],
            ),
            patch.object(
                pending_actions,
                "graphql",
                side_effect=[
                    {"nameWithOwner": repository},
                    {"issue": closed_issue},
                ],
            ) as graphql,
        ):
            snapshot, issues = pending_actions.collect_current_state(repository, "token")

        self.assertEqual([issue["number"] for issue in issues], [77, 88])
        self.assertEqual(snapshot["coverage"], {
            "branches": True,
            "issues": True,
            "pull_requests": True,
        })
        self.assertEqual(
            [issue["number"] for issue in snapshot["active_issues"]],
            [77, 88],
        )
        self.assertEqual(snapshot["active_issues"][1]["status"], "orphaned")
        self.assertEqual(graphql.call_count, 2)
        self.assertEqual(
            graphql.call_args_list[1].args[2],
            {"owner": "example", "name": "project", "number": 88},
        )

    def test_closed_issue_lookup_rejects_mismatched_issue_identity(self):
        with patch.object(
            pending_actions,
            "graphql",
            return_value={"issue": {"number": 99, "state": "CLOSED"}},
        ):
            with self.assertRaisesRegex(
                pending_actions.SnapshotError, "invalid Issue record for #88"
            ):
                pending_actions.collect_referenced_closed_issues(
                    "token", "example", "project", {88}, [],
                )


if __name__ == "__main__":
    unittest.main()
