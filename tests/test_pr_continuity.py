from __future__ import annotations

import urllib.error
import unittest
from unittest.mock import patch

from scripts import check_pr_continuity as continuity


REPOSITORY = "mojtaba-arvin/github-agent-gateway"
TOKEN = "test-token"


def event(body="Closes #77", number=200, sha="current-sha"):
    return {
        "pull_request": {
            "number": number,
            "body": body,
            "head": {"sha": sha},
        }
    }


def cross_reference(number):
    return {
        "event": "cross-referenced",
        "source": {
            "issue": {
                "number": number,
                "pull_request": {"url": f"https://api.github.com/repos/{REPOSITORY}/pulls/{number}"},
            }
        },
    }


def previous_pr(number=100, state="closed", sha="old-sha", branch="fix/issue-77-original", merged_at=None):
    return {
        "number": number,
        "state": state,
        "merged_at": merged_at,
        "head": {"sha": sha, "ref": branch},
    }


class LinkedIssueTests(unittest.TestCase):
    def test_extracts_only_same_repository_closing_references(self):
        body = "Closes #77\nFixes mojtaba-arvin/github-agent-gateway#78\nResolves another-owner/other-repo#79"
        self.assertEqual(continuity.linked_issue_numbers(body, REPOSITORY), [77, 78])

    def test_requires_explicit_supersession_and_reason(self):
        self.assertFalse(continuity.supersession_is_explicit("Supersedes: #100", 100))
        self.assertFalse(
            continuity.supersession_is_explicit(
                "Supersedes: #100\nSupersession reason:", 100
            )
        )
        self.assertTrue(
            continuity.supersession_is_explicit(
                "Supersedes: #100\nSupersession reason: original branch is corrupted",
                100,
            )
        )


class TimelineTests(unittest.TestCase):
    @patch.object(continuity, "api_get")
    def test_paginates_complete_issue_timeline(self, api):
        api.side_effect = [[{"event": "commented"}] * 100, [cross_reference(123)]]
        self.assertEqual(
            continuity.timeline_pull_request_numbers(REPOSITORY, 77, TOKEN),
            [123],
        )
        self.assertEqual(api.call_count, 2)


class ContinuityTests(unittest.TestCase):
    @patch.object(continuity, "api_get")
    def test_blocks_when_predecessor_is_open(self, api):
        api.side_effect = [
            [cross_reference(100)],
            previous_pr(state="open"),
        ]
        failures = continuity.continuity_failures(event(), REPOSITORY, TOKEN)
        self.assertEqual(len(failures), 1)
        self.assertIn("already open", failures[0])
        self.assertIn("fix/issue-77-original", failures[0])

    @patch.object(continuity, "api_get")
    def test_blocks_closed_unmerged_predecessor_when_branch_still_exists(self, api):
        api.side_effect = [
            [cross_reference(100)],
            previous_pr(),
            {"object": {"sha": "old-sha"}},
        ]
        failures = continuity.continuity_failures(event(), REPOSITORY, TOKEN)
        self.assertEqual(len(failures), 1)
        self.assertIn("Reopen that PR", failures[0])

    @patch.object(continuity, "api_get")
    def test_allows_closed_predecessor_only_with_explicit_reason_if_branch_exists(self, api):
        api.side_effect = [
            [cross_reference(100)],
            previous_pr(),
            {"object": {"sha": "old-sha"}},
        ]
        body = "Closes #77\n\nSupersedes: #100\nSupersession reason: original branch cannot be safely updated"
        self.assertEqual(
            continuity.continuity_failures(event(body=body), REPOSITORY, TOKEN),
            [],
        )

    @patch.object(continuity, "api_get")
    def test_blocks_identical_head_sha_even_with_supersession_reason(self, api):
        api.side_effect = [
            [cross_reference(100)],
            previous_pr(sha="current-sha"),
        ]
        body = "Closes #77\nSupersedes: #100\nSupersession reason: duplicate"
        failures = continuity.continuity_failures(event(body=body), REPOSITORY, TOKEN)
        self.assertEqual(len(failures), 1)
        self.assertIn("exact head SHA", failures[0])

    @patch.object(continuity, "api_get")
    def test_ignores_merged_predecessor(self, api):
        api.side_effect = [
            [cross_reference(100)],
            previous_pr(merged_at="2026-12-24T04:00:00Z"),
        ]
        self.assertEqual(
            continuity.continuity_failures(event(), REPOSITORY, TOKEN),
            [],
        )

    @patch.object(continuity, "api_get")
    def test_requires_reason_when_unmerged_predecessor_branch_is_missing(self, api):
        api.side_effect = [
            [cross_reference(100)],
            previous_pr(),
            urllib.error.HTTPError("url", 404, "Not Found", {}, None),
        ]
        failures = continuity.continuity_failures(event(), REPOSITORY, TOKEN)
        self.assertEqual(len(failures), 1)
        self.assertIn("without an explicit technical reason", failures[0])

    @patch.object(continuity, "api_get")
    def test_fails_closed_when_timeline_cannot_be_read(self, api):
        api.side_effect = RuntimeError("API unavailable")
        with self.assertRaises(RuntimeError):
            continuity.continuity_failures(event(), REPOSITORY, TOKEN)


if __name__ == "__main__":
    unittest.main()
