from __future__ import annotations

import argparse
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gateway.api_cli import _safe_execution_error, _safe_task_error, run_execute
from gateway.api_executor import GitHubAPIError
from gateway.api_contract import BOOTSTRAP_SOURCE_COMMIT
from gateway.task import TaskError


class GatewayInstanceCliTests(unittest.TestCase):
    @patch("gateway.api_cli.build_protocol_result")
    @patch("gateway.api_cli.execute")
    def test_run_execute_passes_workflow_minted_app_and_installation_identity(self, execute, build_result):
        config = {
            "schema_version": 1,
            "gateway_repository": "mojtaba-arvin/github-agent-gateway",
            "gateway_repository_id": 1485549376,
            "gateway_app_id": 6081322,
            "gateway_ref": "a" * 40,
            "gateway_visibility": "public",
            "gateway_skill_version": "0.1.0-dev.9",
        }
        payload = {
            "schema_version": 1,
            "request_id": "gateway-qualification-cli-test",
            "operation": "gateway.instance.qualify",
            "target": {"repository": "mojtaba-arvin/github-repository-bootstrap"},
            "params": {"instance_config": config, "required_permissions": {"contents": "read"}},
        }
        build_result.return_value = {"status": "ok"}
        with tempfile.TemporaryDirectory() as directory:
            body = Path(directory) / "request.json"
            output = Path(directory) / "result.json"
            body.write_text("gateway-request:v1\n\n" + json.dumps(payload), encoding="utf-8")
            env = {
                "GH_APP_TOKEN": "installation-token",
                "GATEWAY_DISCOVERY_TOKEN": "gateway-read-token",
                "GATEWAY_APP_ID": "6081322",
                "GATEWAY_INSTALLATION_ID": "444",
            }
            with patch.dict(os.environ, env, clear=True):
                result = run_execute(argparse.Namespace(body_file=str(body), output_file=str(output)))
        self.assertEqual(result, 0)
        self.assertEqual(execute.call_args.kwargs["gateway_token"], "gateway-read-token")
        self.assertEqual(execute.call_args.kwargs["target_app_id"], 6081322)
        self.assertEqual(execute.call_args.kwargs["target_installation_id"], 444)
        self.assertEqual(execute.call_args.args[1], "installation-token")


class BootstrapSourceTokenCliTests(unittest.TestCase):
    @patch("gateway.api_cli.build_protocol_result")
    @patch("gateway.api_cli.execute")
    def test_standard_adoption_passes_source_token_and_installation_identity(self, execute, build_result):
        payload = {
            "schema_version": 1,
            "request_id": "bootstrap-source-token-cli-test",
            "operation": "bootstrap.adoption",
            "target": {"repository": "mojtaba-arvin/resilient-delivery"},
            "params": {
                "contract_version": 1,
                "operation": "preview",
                "source_commit": BOOTSTRAP_SOURCE_COMMIT,
                "profile": "standard-agent",
            },
        }
        build_result.return_value = {"status": "ok"}
        with tempfile.TemporaryDirectory() as directory:
            body = Path(directory) / "request.json"
            output = Path(directory) / "result.json"
            body.write_text("gateway-request:v1\\n\\n" + json.dumps(payload), encoding="utf-8")
            env = {
                "GH_APP_TOKEN": "target-installation-token",
                "GATEWAY_DISCOVERY_TOKEN": "gateway-read-token",
                "GATEWAY_APP_ID": "6081322",
                "GATEWAY_INSTALLATION_ID": "444",
                "GATEWAY_BOOTSTRAP_SOURCE_TOKEN": "source-read-only-token",
                "GATEWAY_BOOTSTRAP_SOURCE_INSTALLATION_ID": "444",
                "GATEWAY_ACTOR_ID": "6056661",
                "GATEWAY_ACTOR_LOGIN": "mojtaba-arvin",
                "GATEWAY_SOURCE_ISSUE_NUMBER": "123",
            }
            with patch.dict(os.environ, env, clear=True):
                result = run_execute(argparse.Namespace(body_file=str(body), output_file=str(output)))
        self.assertEqual(result, 0)
        self.assertEqual(execute.call_args.kwargs["source_app_token"], "source-read-only-token")
        self.assertEqual(execute.call_args.kwargs["source_installation_id"], 444)
        self.assertEqual(execute.call_args.args[1], "target-installation-token")


class SafeTaskErrorTests(unittest.TestCase):
    def test_normalizes_control_characters(self):
        self.assertEqual(_safe_task_error(TaskError("invalid\nrequest\tshape")), "invalid request shape")

    def test_truncates_long_messages(self):
        self.assertEqual(len(_safe_task_error(TaskError("x" * 1000))), 240)

    def test_api_404_is_classified_as_non_retryable_not_found_without_body(self):
        error = GitHubAPIError(404, "private response body")
        error.stage = "branch_ref_lookup"
        message = _safe_execution_error(error)
        self.assertIn("category=NOT_FOUND", message)
        self.assertIn("HTTP 404", message)
        self.assertIn("stage=branch_ref_lookup", message)
        self.assertIn("retryable=false", message)
        self.assertNotIn("private response body", message)

    def test_rate_limit_and_server_errors_are_marked_retryable(self):
        rate_limit = _safe_execution_error(GitHubAPIError(429, "limited"))
        server_error = _safe_execution_error(GitHubAPIError(503, "unavailable"))
        self.assertIn("category=RATE_LIMITED", rate_limit)
        self.assertIn("retryable=true", rate_limit)
        self.assertIn("category=UPSTREAM_ERROR", server_error)
        self.assertIn("retryable=true", server_error)

    def test_api_403_diagnostic_includes_stage_and_accepted_permissions_without_body(self):
        error = GitHubAPIError(403, "sensitive repository response body", {
            "X-Accepted-GitHub-Permissions": "administration=read, contents=write"
        })
        error.stage = "active_ruleset_inventory"
        message = _safe_execution_error(error)
        self.assertIn("HTTP 403", message)
        self.assertIn("stage=active_ruleset_inventory", message)
        self.assertIn("accepted_permissions=administration=read, contents=write", message)
        self.assertIn("category=FORBIDDEN", message)
        self.assertIn("retryable=false", message)
        self.assertNotIn("sensitive repository response body", message)


if __name__ == "__main__":
    unittest.main()
