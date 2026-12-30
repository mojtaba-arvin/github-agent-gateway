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
        rest_closed_issue = {
            "number": 88,
            "title": closed_issue["title"],
            "body": "",
            "state": "closed",
            "updated_at": "2026-12-19T00:00:00Z",
            "assignees": [],
            "labels": [],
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
                return_value={"nameWithOwner": repository},
            ) as graphql,
            patch.object(
                pending_actions,
                "request_json",
                return_value=rest_closed_issue,
            ) as request_json,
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
        graphql.assert_called_once()
        request_json.assert_called_once_with(
            "GET", "https://api.github.com/repos/example/project/issues/88", "token",
        )

    def test_closed_issue_lookup_rejects_mismatched_issue_identity(self):
        with patch.object(
            pending_actions,
            "request_json",
            return_value={"number": 99, "state": "closed"},
        ):
            with self.assertRaisesRegex(
                pending_actions.SnapshotError, "invalid Issue record for #88"
            ):
                pending_actions.collect_referenced_closed_issues(
                    "token", "example", "project", {88}, [],
                )

    def test_closed_pull_request_reference_is_skipped(self):
        closed_pull_request = {
            "number": 88,
            "state": "closed",
            "pull_request": {"url": "https://api.github.com/repos/example/project/pulls/88"},
        }
        with patch.object(
            pending_actions,
            "request_json",
            return_value=closed_pull_request,
        ) as request_json:
            issues = pending_actions.collect_referenced_closed_issues(
                "token", "example", "project", {88}, [],
            )

        self.assertEqual(issues, [])
        request_json.assert_called_once_with(
            "GET", "https://api.github.com/repos/example/project/issues/88", "token",
        )

    def test_missing_referenced_issue_is_ignored(self):
        with patch.object(
            pending_actions,
            "request_json",
            side_effect=pending_actions.GitHubHTTPError(404, "not found"),
        ):
            issues = pending_actions.collect_referenced_closed_issues(
                "token", "example", "project", {88}, [],
            )
        self.assertEqual(issues, [])


    def test_canonical_issue_branch_without_suffix_is_indexed_and_links_open_pr(self):
        issue = {
            "number": 77,
            "title": "canonical branch task",
            "body": "",
            "state": "OPEN",
            "updatedAt": "2026-12-25T23:00:00Z",
            "assignees": {"nodes": []},
            "labels": {"nodes": []},
        }
        pull = {
            "number": 10,
            "headRefName": "fix/issue-77",
            "headRefOid": "a" * 40,
            "updatedAt": "2026-12-25T23:30:00Z",
            "closingIssuesReferences": {"nodes": []},
        }
        ref = {
            "name": "fix/issue-77",
            "target": {
                "oid": "a" * 40,
                "committedDate": "2026-12-25T23:15:00Z",
            },
        }
        snapshot = pending_actions.build_snapshot(
            "example/project",
            {"nameWithOwner": "example/project"},
            [pull],
            [issue],
            [ref],
            {"branches": True, "issues": True, "pull_requests": True},
            generated_at="2026-12-26T00:00:00Z",
        )
        active = snapshot["active_issues"][0]
        self.assertEqual(active["branches"][0]["name"], "fix/issue-77")
        self.assertEqual(active["pull_requests"], [10])
        self.assertEqual(active["relationship_status"], "matched")
        self.assertEqual(active["claim_status"], "claimed")

    def test_issue_branch_token_matches_canonical_recovery_legacy_and_claim_refs(self):
        cases = {
            "fix/issue-77": "77",
            "test/issue-77": "77",
            "fix/issue-77-recovery-1": "77",
            "fix/issue-77-legacy-slug": "77",
            "work/issue-77-execution": "77",
            "fix/issue-770": "770",
            "fix/issue-77x": None,
        }
        for branch, expected in cases.items():
            with self.subTest(branch=branch):
                match = pending_actions.ISSUE_BRANCH.search(branch)
                self.assertEqual(match.group(1) if match else None, expected)

if __name__ == "__main__":
    unittest.main()
