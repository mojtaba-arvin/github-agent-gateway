from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

from gateway.bootstrap_github_api_client import GatewayAppGitHubApiClient, GatewayGitHubApiClientError
from gateway.mutation_lifecycle import mutation_evidence_scope

TOKEN = "ghs_mutation_test_secret"
TARGET = "owner/target"


class FakeResponse:
    status = 200
    headers = {}

    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


class DurableMutationJournalTests(unittest.TestCase):
    def test_mutation_and_readback_events_are_appended_without_payloads_or_tokens(self):
        from gateway.mutation_lifecycle import begin_mutation, finish_mutation, record_readback

        with tempfile.TemporaryDirectory() as directory:
            journal_path = os.path.join(directory, "mutation-journal.jsonl")
            evidence = []
            environment = {
                "GATEWAY_EXECUTION_JOURNAL_PATH": journal_path,
                "GATEWAY_REQUEST_ID": "journal-test-request",
                "GATEWAY_REQUEST_DIGEST": "a" * 64,
                "GATEWAY_TARGET_REPOSITORY": "owner/target",
                "GATEWAY_OPERATION": "bootstrap.adoption",
                "GATEWAY_IDEMPOTENCY_KEY": "template-update-v1:test",
                "GATEWAY_SOURCE_ISSUE_NUMBER": "13553",
                "GATEWAY_CURRENT_RUN_ID": "123456",
            }
            with patch.dict(os.environ, environment):
                with mutation_evidence_scope(evidence, client_family="bootstrap_app"):
                    mutation = begin_mutation(
                        "POST", "/repos/owner/target/git/blobs",
                        {"content": "sensitive-content-must-not-be-written"},
                    )
                    finish_mutation(
                        mutation, status=201, response=b'{"sha":"abc"}', elapsed_ms=12,
                    )
                    record_readback(
                        "GET", "/repos/owner/target/git/blobs/abc",
                        status=200, response=b'{"sha":"abc"}',
                        related_to="/repos/owner/target/git/blobs",
                    )

            with open(journal_path, encoding="utf-8") as journal:
                records = [json.loads(line) for line in journal if line.strip()]
            self.assertEqual(
                [record["event"] for record in records],
                ["mutation_started", "mutation_finished", "readback_recorded"],
            )
            self.assertEqual(records[-1]["request_id"], "journal-test-request")
            self.assertEqual(records[-1]["request_digest"], "a" * 64)
            self.assertEqual(records[-1]["repository"], "owner/target")
            self.assertEqual(records[-1]["operation"], "bootstrap.adoption")
            self.assertEqual(records[-1]["source_issue_number"], "13553")
            self.assertEqual(records[-1]["run_id"], "123456")
            self.assertEqual(records[-1]["mutation"]["sequence"], 1)
            self.assertEqual(
                records[-1]["step_id"],
                f"journal-test-request:1:{records[-1]['mutation']['request_sha256'][:12]}",
            );
            self.assertEqual(records[-1]["mutation"]["readbacks"][0]["observation"], "found")
            serialized = json.dumps(records)
            self.assertNotIn("sensitive-content-must-not-be-written", serialized)
            self.assertNotIn(TOKEN, serialized)

    def test_journal_write_failure_does_not_change_mutation_outcome(self):
        from gateway.mutation_lifecycle import begin_mutation, finish_mutation

        evidence = []
        with patch.dict(os.environ, {"GATEWAY_EXECUTION_JOURNAL_PATH": "/missing-dir/journal.jsonl"}):
            with mutation_evidence_scope(evidence):
                mutation = begin_mutation("POST", "/repos/owner/target/issues", {"title": "test"})
                finish_mutation(mutation, status=201, response=b"{}", elapsed_ms=1)
        self.assertEqual(evidence[0]["outcome"], "accepted")
        self.assertEqual(evidence[0]["journal_persist_error"], "FileNotFoundError")


class SharedMutationLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.client = GatewayAppGitHubApiClient(TOKEN, TARGET)

    def test_bootstrap_mutations_join_shared_evidence_and_graphql_queries_do_not(self):
        evidence = []
        responses = [FakeResponse({"data": {"repository": {"id": "R_target"}}}),
                     FakeResponse({"data": {"createPullRequest": {"pullRequest": {"number": 7}}}})]
        with mutation_evidence_scope(evidence):
            with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", side_effect=responses):
                self.client._request("POST", "graphql", {"query": "query { viewer { login } }"})
                self.client._request("POST", "graphql", {"query": "mutation { createPullRequest(input: {}) { pullRequest { number } } }"})
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0]["client"], "bootstrap_app")
        self.assertEqual(evidence[0]["outcome"], "accepted")
        self.assertTrue(evidence[0]["accepted"])
        self.assertEqual(len(evidence[0]["request_sha256"]), 64)
        self.assertNotIn(TOKEN, json.dumps(evidence))

    def test_http_rejection_is_distinct_from_ambiguous_transport_failure(self):
        rejected = []
        error = urllib.error.HTTPError(
            "https://api.github.com/repos/owner/target/pulls", 422, "Unprocessable",
            {}, io.BytesIO(b"private response body"),
        )
        with mutation_evidence_scope(rejected):
            with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", side_effect=error):
                with self.assertRaises(GatewayGitHubApiClientError):
                    self.client._request("POST", "repos/owner/target/pulls", {"title": "test"})
        self.assertEqual(rejected[0]["outcome"], "rejected")
        self.assertFalse(rejected[0]["accepted"])
        self.assertNotIn("private response body", json.dumps(rejected))

        ambiguous = []
        with mutation_evidence_scope(ambiguous):
            with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", side_effect=urllib.error.URLError("timeout")):
                with self.assertRaises(GatewayGitHubApiClientError):
                    self.client._request("POST", "repos/owner/target/pulls", {"title": "test"})
        self.assertEqual(ambiguous[0]["outcome"], "unconfirmed_transport_error")
        self.assertIsNone(ambiguous[0]["accepted"])

    def test_invalid_success_response_is_accepted_but_unreadable(self):
        evidence = []
        class InvalidResponse(FakeResponse):
            def read(self):
                return b"not-json"
        with mutation_evidence_scope(evidence):
            with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", return_value=InvalidResponse({})):
                with self.assertRaisesRegex(GatewayGitHubApiClientError, "invalid JSON"):
                    self.client._request("POST", "repos/owner/target/pulls", {"title": "test"})
        self.assertEqual(evidence[0]["outcome"], "accepted_unreadable")
        self.assertTrue(evidence[0]["accepted"])

    def test_readback_is_correlated_only_to_exact_or_declared_mutation_path(self):
        from gateway.mutation_lifecycle import begin_mutation, finish_mutation, record_readback
        evidence = []
        with mutation_evidence_scope(evidence, client_family="queue_worker"):
            mutation = begin_mutation("POST", "/repos/owner/target/issues", {"title": "test"})
            finish_mutation(mutation, status=201, response=b'{"number":7}', elapsed_ms=4)
            record_readback("GET", "/repos/owner/target/issues/7", status=200, response=b'{"number":7}')
            self.assertEqual(evidence[0]["readbacks"], [])
            record_readback("GET", "/repos/owner/target/issues/7", status=200,
                            response=b'{"number":7}', related_to="/repos/owner/target/issues")
        self.assertEqual(evidence[0]["client"], "queue_worker")
        self.assertEqual(evidence[0]["readbacks"][0]["observation"], "found")

    def test_evidence_summary_is_compact_and_does_not_expose_payloads(self):
        from gateway.mutation_lifecycle import begin_mutation, finish_mutation, mutation_evidence_summary
        evidence = []
        with mutation_evidence_scope(evidence, client_family="test_client"):
            mutation = begin_mutation("PATCH", "/repos/owner/target", {"secret": "never-store"})
            finish_mutation(mutation, status=200, response=b'{"ok":true}', elapsed_ms=2)
        summary = mutation_evidence_summary(evidence)
        self.assertEqual(summary["mutation_count"], 1)
        self.assertEqual(len(summary["mutation_evidence_sha256"]), 64)
        self.assertNotIn("never-store", json.dumps(summary))
        self.assertNotIn("never-store", json.dumps(evidence))

    def test_graphql_mutation_errors_are_not_reported_as_accepted(self):
        evidence = []
        self.client._target_repository_node_id = "R_target"
        query = "mutation { createPullRequest(input: $input) { pullRequest { number } } }"
        with mutation_evidence_scope(evidence):
            with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen",
                       return_value=FakeResponse({"errors": [{"type": "VALIDATION"}], "data": {}})):
                with self.assertRaisesRegex(GatewayGitHubApiClientError, "GraphQL request returned an error"):
                    self.client.graphql(query, {"input": {"repositoryId": "R_target"}})
        self.assertEqual(evidence[0]["outcome"], "unconfirmed_graphql_errors")
        self.assertIsNone(evidence[0]["accepted"])
        self.assertEqual(evidence[0]["error_count"], 1)


if __name__ == "__main__":
    unittest.main()
