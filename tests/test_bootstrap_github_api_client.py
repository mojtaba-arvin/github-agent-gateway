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

TOKEN = "ghs_example_installation_secret_value"
TARGET = "mojtaba-arvin/github-repository-bootstrap"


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
        self.client = GatewayAppGitHubApiClient(TOKEN, TARGET)

    def test_patch_ref_allows_only_guarded_non_force_target_branch_updates(self):
        target = GatewayAppGitHubApiClient(TOKEN, "mojtaba-arvin/video-service")
        calls = []
        responses = [
            FakeResponse({"data": {"repository": {
                "id": "R_target_node",
                "nameWithOwner": "mojtaba-arvin/video-service",
                "defaultBranchRef": {"name": "develop"},
            }}}),
            FakeResponse({"object": {"sha": "a" * 40}}),
        ]

        def urlopen(request, timeout):
            calls.append((request, timeout))
            return responses[len(calls) - 1]

        endpoint = "repos/mojtaba-arvin/video-service/git/refs/heads/chore/issue-397-bootstrap-adoption"
        payload = {"sha": "b" * 40, "force": False}
        query = "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){id nameWithOwner defaultBranchRef{name}}}"
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", side_effect=urlopen):
            target.graphql(query, {"owner": "mojtaba-arvin", "name": "video-service"})
            result = target.rest("PATCH", endpoint, payload)

        self.assertEqual(result["object"]["sha"], "a" * 40)
        self.assertEqual(len(calls), 2)
        request, timeout = calls[1]
        self.assertEqual(request.get_method(), "PATCH")
        self.assertEqual(request.full_url, "https://api.github.com/" + endpoint)
        self.assertEqual(request.get_header("Authorization"), f"Bearer {TOKEN}")
        self.assertEqual(json.loads(request.data.decode("utf-8")), payload)
        self.assertEqual(timeout, 30)

    def test_patch_ref_requires_verified_target_and_never_updates_default_branch(self):
        target = GatewayAppGitHubApiClient(TOKEN, "mojtaba-arvin/video-service")
        endpoint = "repos/mojtaba-arvin/video-service/git/refs/heads/develop"
        payload = {"sha": "b" * 40, "force": False}
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen") as mocked:
            with self.assertRaisesRegex(ValueError, "default branch must be verified"):
                target.rest("PATCH", endpoint, payload)
        mocked.assert_not_called()

        response = FakeResponse({"data": {"repository": {
            "id": "R_target_node",
            "nameWithOwner": "mojtaba-arvin/video-service",
            "defaultBranchRef": {"name": "develop"},
        }}})
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", return_value=response):
            target.graphql(
                "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){id nameWithOwner defaultBranchRef{name}}}",
                {"owner": "mojtaba-arvin", "name": "video-service"},
            )
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen") as mocked:
            with self.assertRaisesRegex(ValueError, "Direct updates to the target default branch are not allowed"):
                target.rest("PATCH", endpoint, payload)
        mocked.assert_not_called()

    def test_patch_ref_rejects_force_push_and_malformed_payload_before_network(self):
        target = GatewayAppGitHubApiClient(TOKEN, "mojtaba-arvin/video-service")
        endpoint = "repos/mojtaba-arvin/video-service/git/refs/heads/chore/issue-397-bootstrap-adoption"
        invalid_payloads = [
            {"sha": "b" * 40, "force": True},
            {"sha": "b" * 40, "force": False, "extra": "no"},
            {"sha": "not-a-sha", "force": False},
            {"sha": "b" * 40},
        ]
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen") as mocked:
            for payload in invalid_payloads:
                with self.assertRaises(ValueError):
                    target.rest("PATCH", endpoint, payload)
        mocked.assert_not_called()

    def test_patch_ref_rejects_unscoped_or_malformed_ref_paths_before_network(self):
        target = GatewayAppGitHubApiClient(TOKEN, "mojtaba-arvin/video-service")
        payload = {"sha": "b" * 40, "force": False}
        invalid_endpoints = [
            "repos/mojtaba-arvin/other-repo/git/refs/heads/main",
            "repos/mojtaba-arvin/video-service/pulls/398",
            "repos/mojtaba-arvin/video-service/git/refs/heads/../main",
            "repos/mojtaba-arvin/video-service/git/refs/heads/chore//bad",
            "repos/mojtaba-arvin/video-service/git/refs/tags/v1.0.0",
        ]
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen") as mocked:
            for endpoint in invalid_endpoints:
                with self.assertRaises(ValueError):
                    target.rest("PATCH", endpoint, payload)
        mocked.assert_not_called()

    def test_ruleset_inventory_get_is_bounded_and_target_scoped(self):
        calls = []
        endpoint = f"repos/{TARGET}/rulesets?per_page=100"

        def urlopen(request, timeout):
            calls.append((request, timeout))
            return FakeResponse([{"id": 123}])

        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", side_effect=urlopen):
            result = self.client.rest("GET", endpoint)

        self.assertEqual(result, [{"id": 123}])
        self.assertEqual(len(calls), 1)
        request, timeout = calls[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.full_url, "https://api.github.com/" + endpoint)
        self.assertEqual(request.get_header("Authorization"), f"Bearer {TOKEN}")
        self.assertEqual(timeout, 30)

    def test_ruleset_detail_get_is_positive_id_and_target_scoped(self):
        calls = []
        endpoint = f"repos/{TARGET}/rulesets/123"

        def urlopen(request, timeout):
            calls.append((request, timeout))
            return FakeResponse({"id": 123, "enforcement": "active"})

        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", side_effect=urlopen):
            result = self.client.rest("GET", endpoint)

        self.assertEqual(result["id"], 123)
        self.assertEqual(len(calls), 1)
        request, timeout = calls[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.full_url, "https://api.github.com/" + endpoint)
        self.assertEqual(request.get_header("Authorization"), f"Bearer {TOKEN}")
        self.assertEqual(timeout, 30)

    def test_ruleset_get_rejects_unscoped_or_unbounded_routes_before_network(self):
        invalid_endpoints = [
            ("repos/mojtaba-arvin/other-repo/rulesets?per_page=100", "outside the target-scoped installation"),
            (f"repos/{TARGET}/rulesets", "REST GET route is not allowlisted"),
            (f"repos/{TARGET}/rulesets?per_page=50", "REST GET route is not allowlisted"),
            (f"repos/{TARGET}/rulesets?per_page=100&extra=true", "REST GET route is not allowlisted"),
            (f"repos/{TARGET}/rulesets/0", "REST GET route is not allowlisted"),
            (f"repos/{TARGET}/rulesets/abc", "REST GET route is not allowlisted"),
            (f"repos/{TARGET}/rulesets/123/extra", "REST GET route is not allowlisted"),
        ]
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen") as mocked:
            for endpoint, expected_error in invalid_endpoints:
                with self.subTest(endpoint=endpoint):
                    with self.assertRaisesRegex(ValueError, expected_error):
                        self.client.rest("GET", endpoint)
        mocked.assert_not_called()

    def test_graphql_uses_target_app_token_and_exact_repository_variables(self):
        calls = []

        def urlopen(request, timeout):
            calls.append((request, timeout))
            return FakeResponse({"data": {"repository": {"id": "R_target_node", "nameWithOwner": TARGET}}})

        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", side_effect=urlopen):
            result = self.client.graphql(
                "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){nameWithOwner}}",
                {"owner": "mojtaba-arvin", "name": "github-repository-bootstrap"},
            )
        request, timeout = calls[0]
        self.assertEqual(result["repository"]["nameWithOwner"], TARGET)
        self.assertEqual(request.get_header("Authorization"), f"Bearer {TOKEN}")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(timeout, 30)
        self.assertNotIn(TOKEN, repr(self.client))

    def test_target_identity_history_query_uses_bounded_rest_and_maps_identity_fields(self):
        calls = []
        commits = [{
            "sha": "a" * 40,
            "commit": {
                "author": {"name": "Mojtaba Arvin", "email": "m.arvin@live.com"},
                "committer": {"name": "GitHub", "email": "noreply@github.com"},
            },
            "author": {"login": "mojtaba-arvin"},
            "committer": {"login": "web-flow"},
        }]

        def urlopen(request, timeout):
            calls.append((request, timeout))
            return FakeResponse(commits)

        query = (
            "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){"
            "defaultBranchRef{target{... on Commit{history(first:100){"
            "nodes{oid author{name email user{login}} committer{name email user{login}}}}}}}}}"
        )
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", side_effect=urlopen):
            result = self.client.graphql(
                query,
                {"owner": "mojtaba-arvin", "name": "github-repository-bootstrap"},
            )

        history = result["repository"]["defaultBranchRef"]["target"]["history"]["nodes"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["oid"], "a" * 40)
        self.assertEqual(history[0]["author"], {
            "name": "Mojtaba Arvin",
            "email": "m.arvin@live.com",
            "user": {"login": "mojtaba-arvin"},
        })
        self.assertEqual(history[0]["committer"], {
            "name": "GitHub",
            "email": "noreply@github.com",
            "user": {"login": "web-flow"},
        })
        request, timeout = calls[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(
            request.full_url,
            f"https://api.github.com/repos/{TARGET}/commits?per_page=100",
        )
        self.assertEqual(request.get_header("Authorization"), f"Bearer {TOKEN}")
        self.assertEqual(timeout, 30)

    def test_target_identity_history_translation_is_exact(self):
        calls = []
        response = {"data": {"repository": {"id": "R_target_node", "nameWithOwner": TARGET}}}

        def urlopen(request, timeout):
            calls.append(request)
            return FakeResponse(response)

        query = (
            "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){"
            "defaultBranchRef{target{... on Commit{history(first:99){"
            "nodes{oid author{name email user{login}} committer{name email user{login}}}}}}}}}"
        )
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", side_effect=urlopen):
            self.client.graphql(query, {"owner": "mojtaba-arvin", "name": "github-repository-bootstrap"})
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].get_method(), "POST")
        self.assertEqual(calls[0].full_url, "https://api.github.com/graphql")

    def test_retired_history_query_with_order_by_is_not_translated(self):
        calls = []
        response = {"data": {"repository": {"id": "R_target_node", "nameWithOwner": TARGET}}}

        def urlopen(request, timeout):
            calls.append(request)
            return FakeResponse(response)

        query = (
            "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){"
            "defaultBranchRef{target{... on Commit{history(first:100,orderBy:{field:COMMITTED_DATE,direction:DESC}){"
            "nodes{oid author{name email user{login}} committer{name email user{login}}}}}}}}}"
        )
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", side_effect=urlopen):
            self.client.graphql(query, {"owner": "mojtaba-arvin", "name": "github-repository-bootstrap"})
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].get_method(), "POST")
        self.assertEqual(calls[0].full_url, "https://api.github.com/graphql")

    def test_target_identity_history_rest_errors_remain_sanitized(self):
        def urlopen(request, timeout):
            raise urllib.error.HTTPError(
                request.full_url, 403, "Forbidden", {}, io.BytesIO(TOKEN.encode("utf-8"))
            )

        query = (
            "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){"
            "defaultBranchRef{target{... on Commit{history(first:100){"
            "nodes{oid author{name email user{login}} committer{name email user{login}}}}}}}}}"
        )
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", side_effect=urlopen):
            with self.assertRaises(GatewayGitHubApiClientError) as caught:
                self.client.graphql(query, {"owner": "mojtaba-arvin", "name": "github-repository-bootstrap"})
        self.assertIn("HTTP 403", str(caught.exception))
        self.assertNotIn(TOKEN, str(caught.exception))

    def test_create_issue_mutation_requires_and_uses_cached_target_repository_id(self):
        calls = []
        responses = [
            FakeResponse({"data": {"repository": {"id": "R_target_node", "nameWithOwner": TARGET}}}),
            FakeResponse({"data": {"createIssue": {"issue": {"number": 128}}}}),
        ]

        def urlopen(request, timeout):
            calls.append(request)
            return responses[len(calls) - 1]

        snapshot_query = "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){id nameWithOwner}}"
        mutation = "mutation($input:CreateIssueInput!){createIssue(input:$input){issue{number url}}}"
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", side_effect=urlopen):
            self.client.graphql(snapshot_query, {"owner": "mojtaba-arvin", "name": "github-repository-bootstrap"})
            result = self.client.graphql(
                mutation,
                {"input": {"repositoryId": "R_target_node", "title": "chore(bootstrap): adopt baseline", "body": "body"}},
            )
        self.assertEqual(result["createIssue"]["issue"]["number"], 128)
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(call.get_header("Authorization") == f"Bearer {TOKEN}" for call in calls))

    def test_create_pull_request_mutation_uses_cached_target_repository_id(self):
        calls = []
        responses = [
            FakeResponse({"data": {"repository": {"id": "R_target_node", "nameWithOwner": TARGET}}}),
            FakeResponse({"data": {"createPullRequest": {"pullRequest": {"number": 129}}}}),
        ]

        def urlopen(request, timeout):
            calls.append(request)
            return responses[len(calls) - 1]

        snapshot_query = "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){id nameWithOwner}}"
        mutation = "mutation($input:CreatePullRequestInput!){createPullRequest(input:$input){pullRequest{number}}}"
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", side_effect=urlopen):
            self.client.graphql(snapshot_query, {"owner": "mojtaba-arvin", "name": "github-repository-bootstrap"})
            result = self.client.graphql(
                mutation,
                {"input": {"repositoryId": "R_target_node", "title": "chore(bootstrap): adopt baseline"}},
            )
        self.assertEqual(result["createPullRequest"]["pullRequest"]["number"], 129)
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(call.get_header("Authorization") == f"Bearer {TOKEN}" for call in calls))

    def test_target_mutations_reject_missing_or_mismatched_repository_id_before_network(self):
        mutation = "mutation($input:CreateIssueInput!){createIssue(input:$input){issue{number}}}"
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen") as mocked:
            with self.assertRaisesRegex(ValueError, "exact verified target repository"):
                self.client.graphql(mutation, {"input": {"repositoryId": "R_target_node"}})
        mocked.assert_not_called()

        with patch(
            "gateway.bootstrap_github_api_client.urllib.request.urlopen",
            return_value=FakeResponse({"data": {"repository": {"id": "R_target_node", "nameWithOwner": TARGET}}}),
        ) as mocked:
            self.client.graphql(
                "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){id nameWithOwner}}",
                {"owner": "mojtaba-arvin", "name": "github-repository-bootstrap"},
            )
            with self.assertRaisesRegex(ValueError, "exact verified target repository"):
                self.client.graphql(mutation, {"input": {"repositoryId": "R_other_node"}})
        self.assertEqual(mocked.call_count, 1)

    def test_target_mutations_reject_unregistered_operation_even_with_exact_repository_id(self):
        with patch(
            "gateway.bootstrap_github_api_client.urllib.request.urlopen",
            return_value=FakeResponse({"data": {"repository": {"id": "R_target_node", "nameWithOwner": TARGET}}}),
        ) as mocked:
            self.client.graphql(
                "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){id nameWithOwner}}",
                {"owner": "mojtaba-arvin", "name": "github-repository-bootstrap"},
            )
            with self.assertRaisesRegex(ValueError, "exact verified target repository"):
                self.client.graphql(
                    "mutation($input:DeleteIssueInput!){deleteIssue(input:$input){clientMutationId}}",
                    {"input": {"repositoryId": "R_target_node"}},
                )
        self.assertEqual(mocked.call_count, 1)

    def test_public_bootstrap_source_graphql_uses_gateway_read_token_and_is_read_only(self):
        target_client = GatewayAppGitHubApiClient(TOKEN, "mojtaba-arvin/ai-service-marketplace", source_token="gateway-read-token")
        calls = []
        repository = {
            "id": 12345,
            "full_name": "mojtaba-arvin/github-repository-bootstrap",
            "archived": False,
            "disabled": False,
            "default_branch": "main",
        }
        commit = {"sha": "a" * 40, "commit": {"tree": {"sha": "b" * 40}}, "parents": [{"sha": "c" * 40}]}

        def urlopen(request, timeout):
            calls.append((request, timeout))
            return FakeResponse(repository if len(calls) == 1 else commit)

        query = "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){id nameWithOwner isArchived isDisabled defaultBranchRef{name target{oid}}}}"
        variables = {"owner": "mojtaba-arvin", "name": "github-repository-bootstrap"}
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", side_effect=urlopen):
            result = target_client.graphql(query, variables)
        self.assertEqual(result["repository"]["nameWithOwner"], "mojtaba-arvin/github-repository-bootstrap")
        self.assertEqual(result["repository"]["defaultBranchRef"]["target"]["oid"], "a" * 40)
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(request.get_header("Authorization") == "Bearer gateway-read-token" for request, _ in calls))
        self.assertNotIn("gateway-read-token", repr(target_client))
        self.assertNotIn(TOKEN, repr(target_client))
        self.assertTrue(all(request.get_method() == "GET" for request, _ in calls))
        self.assertEqual([timeout for _, timeout in calls], [30, 30])

        commit_query = "query($owner:String!,$name:String!,$expression:String!){repository(owner:$owner,name:$name){object(expression:$expression){... on Commit{oid tree{oid} parents(first:1){nodes{oid}}}}}}"
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", return_value=FakeResponse(commit)) as mocked:
            commit_result = target_client.graphql(commit_query, {**variables, "expression": "a" * 40})
        self.assertEqual(commit_result["repository"]["object"]["tree"]["oid"], "b" * 40)
        self.assertEqual(mocked.call_args.args[0].get_header("Authorization"), "Bearer gateway-read-token")

        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen") as mocked:
            with self.assertRaisesRegex(ValueError, "read-only"):
                target_client.graphql(
                    "mutation($input:CreateIssueInput!){createIssue(input:$input){issue{number}}}",
                    variables,
                )
        mocked.assert_not_called()

    def test_public_source_access_fails_closed_without_gateway_read_token(self):
        target_client = GatewayAppGitHubApiClient(TOKEN, "mojtaba-arvin/ai-service-marketplace")
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen") as mocked:
            with self.assertRaisesRegex(ValueError, "Gateway source read token is required"):
                target_client.graphql(
                    "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){id nameWithOwner isArchived isDisabled defaultBranchRef{name target{oid}}}}",
                    {"owner": "mojtaba-arvin", "name": "github-repository-bootstrap"},
                )
        mocked.assert_not_called()

    def test_graphql_rejects_non_target_and_non_public_source_repositories(self):
        target_client = GatewayAppGitHubApiClient(TOKEN, "mojtaba-arvin/ai-service-marketplace")
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen") as mocked:
            with self.assertRaisesRegex(ValueError, "public source allowlist"):
                target_client.graphql(
                    "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){id}}",
                    {"owner": "someone", "name": "else"},
                )
        mocked.assert_not_called()

    def test_graphql_search_is_bound_to_exact_target(self):
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", return_value=FakeResponse({"data": {"search": {"nodes": []}}})) as mocked:
            self.client.graphql("query($query:String!){search(query:$query,type:ISSUE){nodes{... on Issue{number}}}}", {"query": f"repo:{TARGET} is:issue"})
        self.assertEqual(mocked.call_count, 1)
        with self.assertRaisesRegex(ValueError, "outside the target-scoped installation"):
            self.client.graphql("query($query:String!){search(query:$query,type:ISSUE){nodes{... on Issue{number}}}}", {"query": "repo:someone/else is:issue"})

    def test_graphql_rejects_cross_repository_variables_before_network(self):
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen") as mocked:
            with self.assertRaisesRegex(ValueError, "outside the target-scoped installation"):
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

    def test_rest_allows_exact_target_compare_reads_with_two_full_shas(self):
        calls = []
        base = "a" * 40
        head = "b" * 40

        def urlopen(request, timeout):
            calls.append(request)
            return FakeResponse({
                "merge_base_commit": {"sha": "c" * 40},
                "files": [{"filename": "README.md", "status": "modified"}],
            })

        endpoint = f"repos/{TARGET}/compare/{base}...{head}"
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", side_effect=urlopen):
            result = self.client.rest("GET", endpoint)
        self.assertEqual(result["merge_base_commit"]["sha"], "c" * 40)
        self.assertEqual(result["files"][0]["filename"], "README.md")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].get_method(), "GET")
        self.assertEqual(calls[0].full_url, f"https://api.github.com/{endpoint}")
        self.assertEqual(calls[0].get_header("Authorization"), f"Bearer {TOKEN}")
        with self.assertRaisesRegex(ValueError, "relative allowlisted path"):
            self.client._request("GET", f"repos/{TARGET}/compare/{base}/../{head}")

    def test_rest_rejects_malformed_or_cross_repository_compare_reads(self):
        base = "a" * 40
        head = "b" * 40
        invalid = (
            f"repos/{TARGET}/compare/{base}...{head[:-1]}",
            f"repos/{TARGET}/compare/{base.upper()}...{head}",
            f"repos/someone/else/compare/{base}...{head}",
            f"repos/{TARGET}/compare/main...{head}",
        )
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen") as mocked:
            for endpoint in invalid:
                with self.subTest(endpoint=endpoint):
                    with self.assertRaisesRegex(ValueError, "not allowlisted|target-scoped"):
                        self.client.rest("GET", endpoint)
        mocked.assert_not_called()

    def test_rest_rejects_cross_repository_and_unregistered_routes(self):
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen") as mocked:
            with self.assertRaisesRegex(ValueError, "target-scoped"):
                self.client.rest("POST", "repos/someone/else/git/blobs", {"content": "x"})
            with self.assertRaisesRegex(ValueError, "not allowlisted"):
                self.client.rest("GET", f"repos/{TARGET}/issues")
            with self.assertRaisesRegex(ValueError, "not allowlisted"):
                self.client.rest("GET", f"repos/{TARGET}/commits")
            with self.assertRaisesRegex(ValueError, "not allowlisted"):
                self.client.rest("GET", f"repos/{TARGET}/commits?per_page=99")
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
                self.client.graphql("query($owner:String!,$name:String!){repository(owner:$owner,name:$name){id}}", {"owner": "mojtaba-arvin", "name": "github-repository-bootstrap"})
        self.assertNotIn(TOKEN, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
