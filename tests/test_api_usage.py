from __future__ import annotations

import io
import json
import unittest
import tempfile
import urllib.error
from pathlib import Path
from unittest.mock import patch

from gateway.api_usage import (
    ApiUsageCollector,
    capture_api_usage,
    normalize_route_family,
    operation_variant_for_request,
)
from gateway.api_executor import GitHubAPIError, GitHubClient
from gateway.bootstrap_github_api_client import GatewayAppGitHubApiClient
from gateway.instance import _api_get
from gateway.api_cli import write_usage_artifact


class FakeResponse:
    def __init__(self, body: bytes, status: int = 200, headers: dict | None = None):
        self.body = body
        self.status = status
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, *_args):
        return self.body


class FakeOpener:
    def __init__(self, response):
        self.response = response

    def open(self, *_args, **_kwargs):
        if isinstance(self.response, BaseException):
            raise self.response
        return self.response


class ApiUsageCollectorTests(unittest.TestCase):
    def test_route_family_never_contains_repository_ref_or_query(self):
        route = normalize_route_family(
            "/repos/private-owner/private-repo/git/ref/heads/secret-branch?per_page=100",
            "rest",
        )
        self.assertEqual(route, "repository.git.ref")
        self.assertNotIn("private-owner", route)
        self.assertNotIn("private-repo", route)
        self.assertNotIn("secret-branch", route)

    def test_aggregates_attempts_by_safe_dimensions_and_rate_limit_resource(self):
        collector = ApiUsageCollector("rest.releases.create", "GH-012")
        with patch("gateway.api_usage.time.time", return_value=1797048000):
            collector.record(
                credential_kind="installation",
                api_family="rest",
                method="POST",
                endpoint="/repos/private-owner/private-repo/releases?draft=true",
                status_code=201,
                elapsed_ms=12,
                headers={
                    "X-RateLimit-Limit": "5000",
                    "X-RateLimit-Remaining": "4990",
                    "X-RateLimit-Reset": "1797048000",
                    "X-RateLimit-Resource": "core",
                    "Authorization": "Bearer never-store-this",
                },
            )
            collector.record(
                credential_kind="installation",
                api_family="graphql",
                method="POST",
                endpoint="/graphql",
                status_code=403,
                elapsed_ms=8,
                headers={"X-RateLimit-Resource": "graphql", "X-RateLimit-Remaining": "0"},
                rate_limit_cost=3,
            )
        snapshot = collector.snapshot()
        self.assertEqual(snapshot["schema_version"], 4)
        self.assertEqual(snapshot["request_count"], 2)
        self.assertEqual(snapshot["elapsed_ms"], 20)
        self.assertEqual(len(snapshot["groups"]), 2)
        self.assertEqual({item["status_class"] for item in snapshot["groups"]}, {"2xx", "4xx"})
        rest_group = next(item for item in snapshot["groups"] if item["api_family"] == "rest")
        graphql_group = next(item for item in snapshot["groups"] if item["api_family"] == "graphql")
        self.assertEqual(rest_group["resource_class"], "rest_core")
        self.assertEqual(rest_group["observed_cost_units"], 1)
        self.assertEqual(graphql_group["resource_class"], "graphql_points")
        self.assertEqual(graphql_group["rate_limit_cost"], 3)
        self.assertEqual(graphql_group["observed_cost_units"], 3)
        self.assertEqual(graphql_group["cost_units_known_count"], 1)
        snapshots = {item["resource_class"]: item for item in snapshot["rate_limits"]}
        self.assertEqual(snapshots["rest_core"]["observed_at_epoch"], 1797048000)
        self.assertEqual(snapshots["rest_core"]["remaining_units"], 4990)
        self.assertEqual(snapshots["rest_core"]["reset_at_epoch"], 1797048000)
        serialized = json.dumps(snapshot)
        for secret in ("private-owner", "private-repo", "never-store-this", "Authorization", "draft=true"):
            self.assertNotIn(secret, serialized)
        self.assertEqual(
            {(item["credential_kind"], item["resource"]) for item in snapshot["rate_limits"]},
            {("installation", "core"), ("installation", "graphql")},
        )

    def test_secondary_rate_limit_telemetry_is_a_separate_cooldown_bucket(self):
        collector = ApiUsageCollector("rest.issues.list", "GH-000")
        with patch("gateway.api_usage.time.time", return_value=1000):
            collector.record(
                credential_kind="installation",
                api_family="rest",
                method="GET",
                endpoint="/repos/owner/repo/issues",
                status_code=403,
                elapsed_ms=5,
                headers={
                    "Retry-After": "60",
                    "X-RateLimit-Remaining": "4999",
                    "X-RateLimit-Resource": "core",
                },
                secondary_rate_limit=True,
            )
        snapshot = collector.snapshot()
        group = snapshot["groups"][0]
        self.assertEqual(group["resource_class"], "secondary")
        self.assertTrue(group["secondary_rate_limit"])
        self.assertEqual(group["observed_cost_units"], 0)
        rate_limit = snapshot["rate_limits"][0]
        self.assertEqual(rate_limit["resource_class"], "secondary")
        self.assertEqual(rate_limit["retry_after_epoch"], 1060)
        self.assertEqual(rate_limit["observed_at_epoch"], 1000)
        self.assertTrue(rate_limit["secondary_rate_limit"])
        self.assertNotIn("remaining_units", rate_limit)
        self.assertNotIn("reset_at_epoch", rate_limit)

    def test_markdown_summary_is_safe_and_includes_budget_state(self):
        collector = ApiUsageCollector("rest.releases.create", "GH-012")
        collector.record(
            credential_kind="installation",
            api_family="rest",
            method="POST",
            endpoint="/repos/owner/repo/releases",
            status_code=201,
            elapsed_ms=3,
            headers={
                "X-RateLimit-Limit": "5000",
                "X-RateLimit-Remaining": "4999",
                "X-RateLimit-Reset": "1797048000",
                "X-RateLimit-Resource": "core",
                "Retry-After": "30",
            },
        )
        markdown = collector.render_markdown()
        self.assertIn("HTTP attempts: 1", markdown)
        self.assertIn("installation", markdown)
        self.assertIn("core", markdown)
        self.assertIn("4999", markdown)
        self.assertNotIn("owner/repo", markdown)
        self.assertNotIn("Retry-After:", markdown)

    def test_context_records_only_requests_inside_the_operation_scope(self):
        collector = ApiUsageCollector("test.operation", "GH-000")
        with capture_api_usage(collector):
            collector.record(
                credential_kind="installation",
                api_family="rest",
                method="GET",
                endpoint="/repos/a/b",
                status_code=200,
                elapsed_ms=1,
            )
        self.assertEqual(collector.snapshot()["request_count"], 1)


class ApiClientInstrumentationTests(unittest.TestCase):
    def test_shared_executor_records_successful_app_installation_request(self):
        response = FakeResponse(
            b'{"full_name":"private-owner/private-repo"}',
            headers={"X-RateLimit-Resource": "core", "X-RateLimit-Remaining": "4998"},
        )
        collector = ApiUsageCollector("rest.repository.metadata.get", "GH-001")
        with patch("gateway.api_executor.urllib.request.build_opener", return_value=FakeOpener(response)):
            with capture_api_usage(collector):
                result = GitHubClient("secret-token").get("/repos/private-owner/private-repo")
        self.assertEqual(result["full_name"], "private-owner/private-repo")
        snapshot = collector.snapshot()
        self.assertEqual(snapshot["request_count"], 1)
        self.assertEqual(snapshot["groups"][0]["credential_kind"], "installation")
        self.assertEqual(snapshot["groups"][0]["route_family"], "repository")

    def test_shared_executor_records_graphql_rate_limit_cost_from_response(self):
        response = FakeResponse(
            b'{"data":{"repository":{"name":"private-repo"},"rateLimit":{"cost":1,"remaining":4999}}}',
            headers={"X-RateLimit-Resource": "graphql", "X-RateLimit-Remaining": "4999"},
        )
        collector = ApiUsageCollector("graphql.request", "GH-004", "query")
        with patch("gateway.api_executor.urllib.request.build_opener", return_value=FakeOpener(response)):
            with capture_api_usage(collector):
                result = GitHubClient("secret-token").request(
                    "POST", "/graphql",
                    {"query": "query { repository { name } rateLimit { cost } }"},
                )[0]
        self.assertEqual(result["data"]["rateLimit"]["cost"], 1)
        snapshot = collector.snapshot()
        self.assertEqual(snapshot["request_count"], 1)
        group = snapshot["groups"][0]
        self.assertEqual(group["resource_class"], "graphql_points")
        self.assertEqual(group["observed_cost_units"], 1)
        self.assertEqual(group["cost_units_known_count"], 1)
        self.assertEqual(group["rate_limit_cost"], 1)
        serialized = json.dumps(snapshot)
        self.assertNotIn("private-repo", serialized)
        self.assertNotIn("secret-token", serialized)

    def test_shared_executor_uses_actual_query_cost_extension(self):
        response = FakeResponse(
            b'{"data":{"repository":{"name":"private-repo"}},"extensions":{"cost":{"actualQueryCost":7,"requestedQueryCost":9}}}',
            headers={"X-RateLimit-Resource": "graphql", "X-RateLimit-Remaining": "4990"},
        )
        collector = ApiUsageCollector("graphql.request", "GH-004", "query")
        with patch("gateway.api_executor.urllib.request.build_opener", return_value=FakeOpener(response)):
            with capture_api_usage(collector):
                GitHubClient("secret-token").request(
                    "POST", "/graphql",
                    {"query": "query { repository { name } }"},
                )
        group = collector.snapshot()["groups"][0]
        self.assertEqual(group["observed_cost_units"], 7)
        self.assertEqual(group["cost_units_known_count"], 1)

    def test_shared_executor_records_rate_limited_http_error(self):
        error = urllib.error.HTTPError(
            "https://api.github.com/repos/owner/repo/releases",
            403,
            "Forbidden",
            {"X-RateLimit-Remaining": "0", "X-RateLimit-Resource": "core"},
            io.BytesIO(b"private response body"),
        )
        collector = ApiUsageCollector("rest.releases.create", "GH-012")
        with patch("gateway.api_executor.urllib.request.build_opener", return_value=FakeOpener(error)):
            with capture_api_usage(collector):
                with self.assertRaises(GitHubAPIError):
                    GitHubClient("secret-token").request("POST", "/repos/owner/repo/releases", {})
        snapshot = collector.snapshot()
        self.assertEqual(snapshot["request_count"], 1)
        self.assertEqual(snapshot["groups"][0]["status_class"], "4xx")
        self.assertEqual(snapshot["rate_limits"][0]["remaining"], "0")

    def test_shared_executor_records_secondary_limit_as_global_cooldown(self):
        error = urllib.error.HTTPError(
            "https://api.github.com/repos/owner/repo/issues",
            403,
            "Forbidden",
            {
                "Retry-After": "60",
                "X-RateLimit-Remaining": "4999",
                "X-RateLimit-Resource": "core",
            },
            io.BytesIO(b'{"message":"You have exceeded a secondary rate limit."}'),
        )
        collector = ApiUsageCollector("rest.issues.list", "GH-000")
        with patch("gateway.api_usage.time.time", return_value=1000):
            with patch("gateway.api_executor.urllib.request.build_opener", return_value=FakeOpener(error)):
                with capture_api_usage(collector):
                    with self.assertRaises(GitHubAPIError) as caught:
                        GitHubClient("secret-token").request("GET", "/repos/owner/repo/issues")
        self.assertTrue(caught.exception.rate_limited)
        self.assertTrue(caught.exception.secondary_rate_limited)
        rate_limit = collector.snapshot()["rate_limits"][0]
        self.assertEqual(rate_limit["resource_class"], "secondary")
        self.assertEqual(rate_limit["retry_after_epoch"], 1060)
        self.assertNotIn("remaining_units", rate_limit)

    def test_bootstrap_adapter_records_target_and_source_installation_reads(self):
        target = GatewayAppGitHubApiClient("target-token", "owner/target", source_token="source-token")
        collector = ApiUsageCollector("bootstrap.adoption", "GH-021")
        response = FakeResponse(b'{"ok":true}', headers={"X-RateLimit-Resource": "core"})
        with patch("gateway.bootstrap_github_api_client.urllib.request.urlopen", return_value=response):
            with capture_api_usage(collector):
                target._request("GET", "repos/owner/target/releases")
                target._public_source_rest("repos/mojtaba-arvin/github-repository-bootstrap")
        snapshot = collector.snapshot()
        self.assertEqual(snapshot["request_count"], 2)
        self.assertEqual({item["credential_kind"] for item in snapshot["groups"]}, {"installation"})
        self.assertEqual({item["route_family"] for item in snapshot["groups"]},
                         {"repository.releases", "repository"})

    def test_instance_discovery_records_installation_token_read(self):
        collector = ApiUsageCollector("gateway.instance.qualify", "GH-022")
        response = FakeResponse(b'{"id":123}', headers={"X-RateLimit-Resource": "core"})
        with patch("gateway.instance.urllib.request.build_opener", return_value=FakeOpener(response)):
            with capture_api_usage(collector):
                payload, _ = _api_get("/repos/owner/repo", "installation-token")
        self.assertEqual(payload, {"id": 123})
        snapshot = collector.snapshot()
        self.assertEqual(snapshot["request_count"], 1)
        self.assertEqual(snapshot["groups"][0]["credential_kind"], "installation")


    def test_projects_v2_provisioner_separates_installation_and_user_api_usage(self):
        from gateway import projects_v2_executor

        collector = ApiUsageCollector("projects.v2.provision", "MAINTAINER-PROJECTS-V2")
        responses = [
            FakeResponse(b'{"number":1,"state":"open"}', headers={"X-RateLimit-Resource": "core"}),
            FakeResponse(b'{"data":{"viewer":{"login":"owner"}}}', headers={"X-RateLimit-Resource": "graphql"}),
        ]
        with patch("gateway.projects_v2_executor.urllib.request.urlopen", side_effect=responses):
            with capture_api_usage(collector):
                projects_v2_executor.request_json(
                    "https://api.github.com/repos/private-owner/private-repo/issues/1",
                    "installation-token",
                )
                projects_v2_executor.request_json(
                    "https://api.github.com/graphql",
                    "project-only-token",
                    method="POST",
                    payload={"query": "query { viewer { login } }"},
                    credential_kind="user",
                )
        snapshot = collector.snapshot()
        self.assertEqual(snapshot["request_count"], 2)
        self.assertEqual({item["credential_kind"] for item in snapshot["groups"]}, {"installation", "user"})
        self.assertEqual({item["rate_limit_resource"] for item in snapshot["groups"]}, {"core", "graphql"})
        serialized = json.dumps(snapshot)
        for secret in ("private-owner", "private-repo", "installation-token", "project-only-token"):
            self.assertNotIn(secret, serialized)


    def test_queue_api_usage_separates_job_token_and_installation_actions_reads(self):
        from scripts import process_gateway_queue

        collector = ApiUsageCollector("gateway.queue.scan", "GATEWAY-QUEUE")
        process_gateway_queue.MUTATION_EVIDENCE.clear()
        responses = [
            FakeResponse(b'{"number":1}', headers={"X-RateLimit-Resource": "core", "X-RateLimit-Remaining": "4900"}),
            FakeResponse(b'{"workflow_runs":[]}', headers={"X-RateLimit-Resource": "core", "X-RateLimit-Remaining": "4899"}),
        ]
        with patch.dict("os.environ", {
            "GITHUB_REPOSITORY": "mojtaba-arvin/github-agent-gateway",
            "GATEWAY_REPOSITORY_ID": "123456789",
            "GATEWAY_ACTIONS_READ_TOKEN": "app-installation-secret",
            "GATEWAY_GH_TOKEN_CREDENTIAL_KIND": "job_token",
        }):
            with patch("scripts.process_gateway_queue.urllib.request.urlopen", side_effect=responses):
                with capture_api_usage(collector):
                    process_gateway_queue.api(
                        "job-token-secret", "GET",
                        "/repos/mojtaba-arvin/github-agent-gateway/issues/1?per_page=1",
                    )
                    process_gateway_queue.api(
                        "job-token-secret", "GET",
                        "/repos/mojtaba-arvin/github-agent-gateway/actions/runs?per_page=1",
                    )
        snapshot = collector.snapshot()
        self.assertEqual(snapshot["request_count"], 2)
        self.assertEqual({item["credential_kind"] for item in snapshot["groups"]}, {"job_token", "installation"})
        self.assertEqual({item["route_family"] for item in snapshot["groups"]}, {"repository.issues", "repository.actions"})
        serialized = json.dumps(snapshot)
        self.assertNotIn("job-token-secret", serialized)
        self.assertNotIn("app-installation-secret", serialized)

    def test_queue_api_usage_records_rate_limited_http_error(self):
        from scripts import process_gateway_queue

        collector = ApiUsageCollector("gateway.queue.scan", "GATEWAY-QUEUE")
        error = urllib.error.HTTPError(
            "https://api.github.com/repos/private-owner/private-repo/issues",
            403, "Forbidden", {"X-RateLimit-Resource": "core", "X-RateLimit-Remaining": "0"},
            io.BytesIO(b"rate limited"),
        )
        with patch.dict("os.environ", {"GATEWAY_GH_TOKEN_CREDENTIAL_KIND": "job_token"}):
            with patch("scripts.process_gateway_queue.urllib.request.urlopen", side_effect=error):
                with capture_api_usage(collector):
                    with self.assertRaises(process_gateway_queue.QueueAPIError):
                        process_gateway_queue.api("job-token-secret", "GET", "/repos/private-owner/private-repo/issues")
        snapshot = collector.snapshot()
        self.assertEqual(snapshot["request_count"], 1)
        self.assertEqual(snapshot["groups"][0]["status_class"], "4xx")
        self.assertEqual(snapshot["rate_limits"][0]["resource"], "core")
        self.assertNotIn("private-owner", json.dumps(snapshot))
        self.assertNotIn("job-token-secret", json.dumps(snapshot))


    def test_preview_queue_recovery_persists_installation_api_usage_artifact(self):
        from scripts import process_gateway_queue, recover_stale_queue_runs

        with tempfile.TemporaryDirectory() as directory:
            artifact = Path(directory) / "preview-wake-api-usage.json"
            output = Path(directory) / "github-output.txt"
            summary_file = Path(directory) / "step-summary.md"

            def fake_reconcile(token, owner, name, now, exact_run_ids=None):
                response = FakeResponse(
                    b'{"workflow_runs":[]}',
                    headers={"X-RateLimit-Resource": "core", "X-RateLimit-Remaining": "4800"},
                )
                with patch("scripts.process_gateway_queue.urllib.request.urlopen", return_value=response):
                    process_gateway_queue.api(
                        token, "GET",
                        "/repos/mojtaba-arvin/github-agent-gateway/actions/workflows/gateway-inbox-queue.yml",
                    )
                return {
                    "repository_stale_inventory": {"available": True, "sample_limited": False, "cancelled_run_ids": []},
                    "exact_run_recovery": [],
                    "repository_inventory_deferred": False,
                    "queue_worker_recovery": {
                        "cancelled_run_ids": [], "dispatch_required": True,
                        "queued_after": 0, "in_progress_after": 0,
                    },
                }

            with patch.dict("os.environ", {
                "GH_TOKEN": "preview-app-installation-secret",
                "GITHUB_REPOSITORY": "mojtaba-arvin/github-agent-gateway",
                "GATEWAY_API_USAGE_FILE": str(artifact),
                "GATEWAY_GH_TOKEN_CREDENTIAL_KIND": "installation",
                "GITHUB_OUTPUT": str(output),
                "GITHUB_STEP_SUMMARY": str(summary_file),
            }):
                with patch("scripts.recover_stale_queue_runs.reconcile_recovery", side_effect=fake_reconcile):
                    recover_stale_queue_runs.main()

            snapshot = json.loads(artifact.read_text(encoding="utf-8"))
            self.assertEqual(snapshot["request_count"], 1)
            self.assertEqual(snapshot["groups"][0]["credential_kind"], "installation")
            self.assertEqual(snapshot["groups"][0]["route_family"], "repository.actions")
            self.assertNotIn("preview-app-installation-secret", json.dumps(snapshot))

    def test_apply_workflow_uploads_sanitized_usage_artifact(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        self.assertIn("GATEWAY_API_USAGE_FILE: gateway-api-usage.json", workflow)
        self.assertIn("actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02", workflow)
        self.assertIn("path: gateway-api-usage.json", workflow)
        self.assertIn("retention-days: 30", workflow)
        self.assertIn("hashFiles('gateway-api-usage.json')", workflow)

    def test_operation_variant_separates_graphql_and_bootstrap_cost_profiles(self):
        self.assertEqual(
            operation_variant_for_request("graphql.request", {}, graphql_mutation=True),
            "mutation",
        )
        self.assertEqual(
            operation_variant_for_request("graphql.request", {}, graphql_mutation=False),
            "query",
        )
        self.assertEqual(
            operation_variant_for_request(
                "bootstrap.adoption", {"operation": "template_update_apply"},
            ),
            "template_update_apply",
        )
        self.assertEqual(
            operation_variant_for_request(
                "bootstrap.self_adoption", {"operation": "preview"},
            ),
            "preview",
        )
        self.assertEqual(
            operation_variant_for_request(
                "bootstrap.adoption", {"operation": "unrecognized"},
            ),
            "unknown",
        )
        self.assertEqual(operation_variant_for_request("rest.issues.list", {}), "default")

    def test_collector_accepts_an_explicit_operation_variant(self):
        usage = ApiUsageCollector("graphql.request", "GH-004", "mutation")
        snapshot = usage.snapshot()
        self.assertEqual(snapshot["operation_variant"], "mutation")
        self.assertEqual(snapshot["schema_version"], 4)

    def test_usage_artifact_persists_only_sanitized_aggregate(self):
        collector = ApiUsageCollector("rest.releases.create", "GH-012")
        collector.record(
            credential_kind="installation",
            api_family="rest",
            method="POST",
            endpoint="/repos/private-owner/private-repo/releases?draft=true",
            status_code=201,
            elapsed_ms=12,
            headers={
                "X-RateLimit-Limit": "5000",
                "X-RateLimit-Remaining": "4990",
                "X-RateLimit-Resource": "core",
                "Authorization": "Bearer never-store-this",
            },
        )
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "usage.json"
            self.assertTrue(write_usage_artifact(collector, target))
            payload = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(payload["request_count"], 1)
        self.assertEqual(payload["groups"][0]["credential_kind"], "installation")
        self.assertEqual(payload["rate_limits"][0]["remaining"], "4990")
        serialized = json.dumps(payload)
        for secret in ("private-owner", "private-repo", "never-store-this", "Authorization", "draft=true"):
            self.assertNotIn(secret, serialized)


if __name__ == "__main__":
    unittest.main()
