from __future__ import annotations

import unittest
from unittest.mock import patch

from scripts import openstrategist_collection as collection
from scripts.openstrategist_ingest import markdown_summary, select_batch


class ExactRepositoryTokenTests(unittest.TestCase):
    def test_token_request_is_limited_to_the_exact_repository_and_read_permissions(self):
        client = collection.GitHubAppClient("app-jwt")
        with patch.object(client, "request", return_value=({"token": "short-lived"}, {})) as request:
            token = client.create_installation_token(77, repository_ids=[12345])
        self.assertEqual(token, "short-lived")
        args, kwargs = request.call_args
        self.assertEqual(args[0], "POST")
        self.assertEqual(args[1], "/app/installations/77/access_tokens")
        self.assertEqual(args[2]["repository_ids"], [12345])
        self.assertEqual(args[2]["permissions"], collection.SOURCE_PERMISSIONS)
        self.assertTrue(all(value == "read" for value in args[2]["permissions"].values()))

    def test_empty_or_duplicate_repository_scope_is_rejected(self):
        client = collection.GitHubAppClient("app-jwt")
        with self.assertRaises(collection.CollectionError):
            client.create_installation_token(77, repository_ids=[])
        with self.assertRaises(collection.CollectionError):
            client.create_installation_token(77, repository_ids=[123, 123])


class BatchSelectionTests(unittest.TestCase):
    def test_batches_rotate_without_starving_later_repositories(self):
        repositories = [{"repository_id": number} for number in range(1, 61)]
        first = select_batch(repositories, run_number=1, batch_size=25)
        second = select_batch(repositories, run_number=2, batch_size=25)
        third = select_batch(repositories, run_number=3, batch_size=25)
        self.assertEqual(len(first), 25)
        self.assertEqual(len(second), 25)
        self.assertEqual(len(third), 25)
        self.assertEqual(len({item["repository_id"] for item in first + second + third}), 60)
        self.assertEqual(select_batch(repositories, run_number=4, batch_size=25)[0]["repository_id"], 16)

    def test_batch_size_is_bounded(self):
        with self.assertRaises(ValueError):
            select_batch([{"repository_id": 1}], run_number=1, batch_size=26)


class InboxSummaryTests(unittest.TestCase):
    def test_summary_is_sanitized_and_reports_counts(self):
        summary = {
            "run_id": "123",
            "run_attempt": "1",
            "discovered": 3,
            "selected": 2,
            "succeeded": 1,
            "failed": 1,
            "evidence_count": 8,
            "results": [
                {"repository_id": 11, "full_name": "owner/public-repo", "status": "collected", "evidence_count": 8, "coverage_gaps": 1},
                {"repository_id": 12, "full_name": "owner/other-repo", "status": "failed", "evidence_count": 0, "coverage_gaps": 0, "failure_code": "CollectionError"},
            ],
        }
        rendered = markdown_summary(summary)
        self.assertIn("https://github.com/owner/public-repo", rendered)
        self.assertIn("failed", rendered)
        self.assertNotIn("token", rendered.lower())
        self.assertNotIn("private-key", rendered.lower())


if __name__ == "__main__":
    unittest.main()
