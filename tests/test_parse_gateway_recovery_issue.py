from __future__ import annotations

import base64
import json
import unittest
from unittest.mock import patch

from scripts import process_gateway_queue as queue
from scripts.parse_gateway_recovery_issue import parse_gateway_recovery_issue


class ParseGatewayRecoveryIssueTests(unittest.TestCase):
    def setUp(self):
        self.issue = {
            "number": 42,
            "state": "open",
            "title": "[Gateway Recovery] clear pending no-op admissions",
            "user": {"id": 6056661, "login": "mojtaba-arvin"},
            "body": (
                "gateway-recovery:v1\n"
                "run_ids=52229450464,52229447584\n"
                "reason=pre-18298 no-op Batch Admission backlog\n"
            ),
        }
        policy = {"owner": "mojtaba-arvin", "trusted_actor_ids": [6056661]}
        self.policy_file = {
            "encoding": "base64",
            "content": base64.b64encode(json.dumps(policy).encode("utf-8")).decode("ascii"),
        }

    def _api(self, token, method, path, payload=None):
        if method == "GET" and path == "/repos/mojtaba-arvin/repo/issues/42":
            return self.issue, {}
        if method == "GET" and path == (
            "/repos/mojtaba-arvin/repo/contents/.github/control-plane-policy.json?ref=main"
        ):
            return self.policy_file, {}
        raise AssertionError(f"Unexpected GitHub API call: {method} {path}")

    def test_trusted_owner_issue_yields_exact_unique_run_ids(self):
        with patch.object(queue, "api", side_effect=self._api):
            result = parse_gateway_recovery_issue("token", "mojtaba-arvin", "repo", 42)

        self.assertEqual(result["run_ids"], [52229450464, 52229447584])
        self.assertEqual(
            result["exact_stale_run_ids"], "52229450464,52229447584"
        )
        self.assertEqual(result["actor_id"], 6056661)

    def test_untrusted_issue_author_is_rejected(self):
        self.issue["user"] = {"id": 1234, "login": "untrusted"}
        with patch.object(queue, "api", side_effect=self._api):
            with self.assertRaisesRegex(ValueError, "trusted repository owner"):
                parse_gateway_recovery_issue("token", "mojtaba-arvin", "repo", 42)

    def test_duplicate_run_ids_are_rejected(self):
        self.issue["body"] = (
            "gateway-recovery:v1\n"
            "run_ids=52229450464,52229450464\n"
        )
        with patch.object(queue, "api", side_effect=self._api):
            with self.assertRaisesRegex(ValueError, "positive and unique"):
                parse_gateway_recovery_issue("token", "mojtaba-arvin", "repo", 42)

    def test_more_than_five_run_ids_are_rejected(self):
        self.issue["body"] = (
            "gateway-recovery:v1\n"
            "run_ids=1,2,3,4,5,6\n"
        )
        with patch.object(queue, "api", side_effect=self._api):
            with self.assertRaisesRegex(ValueError, "one to five"):
                parse_gateway_recovery_issue("token", "mojtaba-arvin", "repo", 42)

    def test_non_recovery_issue_is_rejected(self):
        self.issue["body"] = "gateway-request:v1\n{}"
        with patch.object(queue, "api", side_effect=self._api):
            with self.assertRaisesRegex(ValueError, "body marker"):
                parse_gateway_recovery_issue("token", "mojtaba-arvin", "repo", 42)

    def test_queue_drain_mode_allows_broad_recovery_without_exact_ids(self):
        self.issue["body"] = (
            "gateway-recovery:v1\n"
            "mode=queue-drain\n"
            "reason=coalesce duplicate queue scans\n"
        )
        with patch.object(queue, "api", side_effect=self._api):
            result = parse_gateway_recovery_issue("token", "mojtaba-arvin", "repo", 42)

        self.assertEqual(result["mode"], "queue-drain")
        self.assertEqual(result["run_ids"], [])
        self.assertEqual(result["exact_stale_run_ids"], "")

    def test_unknown_recovery_mode_is_rejected(self):
        self.issue["body"] = (
            "gateway-recovery:v1\n"
            "mode=cancel-everything\n"
        )
        with patch.object(queue, "api", side_effect=self._api):
            with self.assertRaisesRegex(ValueError, "mode must be exact or queue-drain"):
                parse_gateway_recovery_issue("token", "mojtaba-arvin", "repo", 42)


if __name__ == "__main__":
    unittest.main()
