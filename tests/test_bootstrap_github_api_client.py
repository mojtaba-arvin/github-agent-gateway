from __future__ import annotations

import io
import json
import unittest
import urllib.error
from unittest.mock import patch

from gateway.bootstrap_github_api_client import (
    GatewayAppGitHubApiClient,
    GatewayGitHubApiClientError,
)

TOKEN = "ghs_target_installation_secret_value"
SOURCE_TOKEN = "ghs_source_installation_secret_value"
TARGET = "example-org/example-repo"
SOURCE = "mojtaba-arvin/github-repository-bootstrap"


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


class GatewayAppGitHubApiClientTests(unittest.TestCase):
    def setUp(self):
        self.client = GatewayAppGitHubApiClient(
            TOKEN, TARGET, source_installation_token=SOURCE_TOKEN, source_repository=SOURCE
        )

    def test_graphql_uses_target_app_token_and_exact_repository_variables(self):
        calls = []

        def urlopen(request, timeout):
            calls.append((request, timeout))
            return FakeResponse({"data": {"repository": {"nameWithOwner": TARGET}}})

        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", side_effect=urlopen):
            result = self.client.graphql(
                "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){nameWithOwner}}",
                {"owner": "example-org", "name": "example-repo"},
            )
        request, timeout = calls[0]
        self.assertEqual(result["repository"]["nameWithOwner"], TARGET)
        self.assertEqual(request.get_header("Authorization"), f"Bearer {TOKEN}")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(timeout, 30)
        self.assertNotIn(TOKEN, repr(self.client))

    def test_bootstrap_source_graphql_uses_separate_read_only_source_token(self):
        calls = []

        def urlopen(request, timeout):
            calls.append(request)
            return FakeResponse({"data": {"repository": {"nameWithOwner": SOURCE}}})

        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", side_effect=urlopen):
            result = self.client.graphql(
                "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){nameWithOwner}}",
                {"owner": "mojtaba-arvin", "name": "github-repository-bootstrap"},
            )
        self.assertEqual(result["repository"]["nameWithOwner"], SOURCE)
        self.assertEqual(calls[0].get_header("Authorization"), f"Bearer {SOURCE_TOKEN}")
        self.assertNotIn(SOURCE_TOKEN, repr(self.client))

    def test_source_graphql_cannot_embed_another_repository(self):
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen") as mocked:
            with self.assertRaisesRegex(ValueError, "exact source repository variables"):
                self.client.graphql(
                    'query($owner:String!,$name:String!){repository(owner:$owner,name:$name){id} other:repository(owner:"someone",name:"else"){id}}',
                    {"owner": "mojtaba-arvin", "name": "github-repository-bootstrap"},
                )
        mocked.assert_not_called()

    def test_source_repository_must_be_the_canonical_bootstrap_repository(self):
        with self.assertRaisesRegex(ValueError, "canonical Bootstrap repository"):
            GatewayAppGitHubApiClient(
                TOKEN,
                TARGET,
                source_installation_token=SOURCE_TOKEN,
                source_repository="someone/else",
            )

    def test_source_graphql_is_read_only_and_rejects_mutations_before_network(self):
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen") as mocked:
            with self.assertRaisesRegex(ValueError, "read-only GraphQL"):
                self.client.graphql(
                    "mutation($input:CreateIssueInput!){createIssue(input:$input){issue{number}}}",
                    {"owner": "mojtaba-arvin", "name": "github-repository-bootstrap"},
                )
        mocked.assert_not_called()

    def test_source_reads_fail_closed_when_source_token_is_missing(self):
        target_only = GatewayAppGitHubApiClient(TOKEN, TARGET)
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen") as mocked:
            with self.assertRaisesRegex(ValueError, "outside the exact target/source"):
                target_only.graphql(
                    "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){id}}",
                    {"owner": "mojtaba-arvin", "name": "github-repository-bootstrap"},
                )
        mocked.assert_not_called()


    def test_graphql_search_is_bound_to_exact_target(self):
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", return_value=FakeResponse({"data": {"search": {"nodes": []}}})) as mocked:
            self.client.graphql("query($query:String!){search(query:$query,type:ISSUE){nodes{... on Issue{number}}}}", {"query": f"repo:{TARGET} is:issue"})
        self.assertEqual(mocked.call_count, 1)
        with self.assertRaisesRegex(ValueError, "outside the exact target repository"):
            self.client.graphql("query($query:String!){search(query:$query,type:ISSUE){nodes{... on Issue{number}}}}", {"query": "repo:someone/else is:issue"})

    def test_graphql_rejects_cross_repository_variables_before_network(self):
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen") as mocked:
            with self.assertRaisesRegex(ValueError, "outside the exact target/source repository allowlist"):
                self.client.graphql("query($owner:String!,$name:String!){repository(owner:$owner,name:$name){id}}", {"owner": "someone", "name": "else"})
        mocked.assert_not_called()

    def test_rest_allows_only_target_git_writes_and_release_inventory_reads(self):
        calls = []

        def urlopen(request, timeout):
            calls.append(request)
            if request.get_method() == "GET":
                return FakeResponse([{"tag_name": "v0.1.0"}])
            return FakeResponse({"sha": "a" * 40})

        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", side_effect=urlopen):
            created = self.client.rest("POST", f"repos/{TARGET}/git/blobs", {"content": "eA==", "encoding": "base64"})
            releases = self.client.rest("GET", f"repos/{TARGET}/releases?per_page=100")
        self.assertEqual(created["sha"], "a" * 40)
        self.assertEqual(releases[0]["tag_name"], "v0.1.0")
        self.assertEqual([request.get_method() for request in calls], ["POST", "GET"])
        self.assertTrue(all(request.get_header("Authorization") == f"Bearer {TOKEN}" for request in calls))

    def test_rest_rejects_cross_repository_and_unregistered_routes(self):
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen") as mocked:
            with self.assertRaisesRegex(ValueError, "exact target repository"):
                self.client.rest("POST", "repos/someone/else/git/blobs", {"content": "x"})
            with self.assertRaisesRegex(ValueError, "exact target repository"):
                self.client.rest("POST", f"repos/{SOURCE}/git/blobs", {"content": "x"})
            with self.assertRaisesRegex(ValueError, "not allowlisted"):
                self.client.rest("GET", f"repos/{TARGET}/issues")
            with self.assertRaisesRegex(ValueError, "not allowlisted"):
                self.client.rest("DELETE", f"repos/{TARGET}/git/refs/heads/main")
        mocked.assert_not_called()

    def test_http_errors_do_not_echo_response_body_or_token(self):
        def urlopen(request, timeout):
            raise urllib.error.HTTPError(
                request.full_url, 403, "Forbidden", {}, io.BytesIO(TOKEN.encode("utf-8"))
            )

        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", side_effect=urlopen):
            with self.assertRaises(GatewayGitHubApiClientError) as caught:
                self.client.rest("GET", f"repos/{TARGET}/releases?per_page=100")
        self.assertIn("HTTP 403", str(caught.exception))
        self.assertNotIn(TOKEN, str(caught.exception))

    def test_invalid_graphql_response_fails_closed(self):
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", return_value=FakeResponse({"errors": [{"message": TOKEN}]})):
            with self.assertRaisesRegex(GatewayGitHubApiClientError, "returned an error") as caught:
                self.client.graphql("query($owner:String!,$name:String!){repository(owner:$owner,name:$name){id}}", {"owner": "example-org", "name": "example-repo"})
        self.assertNotIn(TOKEN, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
