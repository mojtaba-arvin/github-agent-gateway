"""Tests for sanitized API telemetry in workflow-owned HTTP clients."""
from __future__ import annotations

import json
import unittest
from urllib.error import HTTPError, URLError
from unittest.mock import patch

from scripts import observe_target_workflows as observer
from scripts import agent_native_process_watchdog as watchdog


class _Response:
    status = 200
    headers = {"X-RateLimit-Resource": "core", "X-RateLimit-Remaining": "42"}

    def __init__(self, body=b"{}"):
        self.body = body

    def read(self, *_args):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class WorkflowApiUsageTests(unittest.TestCase):
    @patch("scripts.observe_target_workflows.record_api_request")
    @patch("scripts.observe_target_workflows.begin_mutation", return_value=None)
    @patch("scripts.observe_target_workflows.finish_mutation")
    @patch("scripts.observe_target_workflows.record_readback")
    @patch("scripts.observe_target_workflows.urllib.request.urlopen", return_value=_Response())
    def test_target_observer_records_successful_installation_attempt(
        self, _urlopen, _readback, _finish, _begin, record
    ):
        observer.request("installation-token", "GET", "/repos/example/repo/actions/runs/1")
        record.assert_called_once()
        values = record.call_args.kwargs
        self.assertEqual(values["credential_kind"], "installation")
        self.assertEqual(values["method"], "GET")
        self.assertEqual(values["status_code"], 200)
        self.assertEqual(values["endpoint"], "/repos/example/repo/actions/runs/1")

    @patch("scripts.observe_target_workflows.record_api_request")
    @patch("scripts.observe_target_workflows.begin_mutation", return_value=None)
    @patch("scripts.observe_target_workflows.finish_mutation")
    @patch("scripts.observe_target_workflows.record_readback")
    @patch("scripts.observe_target_workflows.urllib.request.urlopen")
    def test_target_observer_records_http_error_attempt(
        self, urlopen_mock, _readback, _finish, _begin, record
    ):
        urlopen_mock.side_effect = HTTPError(
            "https://api.github.com/repos/example/repo/actions/runs/1",
            403, "forbidden", {"X-RateLimit-Resource": "core"}, None
        )
        with self.assertRaises(observer.APIError):
            observer.request("installation-token", "GET", "/repos/example/repo/actions/runs/1")
        self.assertEqual(record.call_args.kwargs["status_code"], 403)

    @patch("scripts.agent_native_process_watchdog.record_api_request")
    @patch("scripts.agent_native_process_watchdog.urlopen", return_value=_Response(b'{"ok":true}'))
    def test_watchdog_records_success_and_preserves_job_token_class(self, _urlopen, record):
        payload, _headers = watchdog.request_json(
            "POST", "/repos/example/repo/issues/7506/comments", "job-token",
            {"body": "audit"}, credential_kind="job_token"
        )
        self.assertEqual(payload, {"ok": True})
        record.assert_called_once()
        values = record.call_args.kwargs
        self.assertEqual(values["credential_kind"], "job_token")
        self.assertEqual(values["status_code"], 200)

    @patch("scripts.agent_native_process_watchdog.record_api_request")
    @patch("scripts.agent_native_process_watchdog.urlopen")
    def test_watchdog_records_http_error_attempt(self, urlopen_mock, record):
        urlopen_mock.side_effect = HTTPError(
            "https://api.github.com/repos/mojtaba-arvin/agent-native",
            403, "forbidden", {"X-RateLimit-Resource": "core"}, None
        )
        with self.assertRaises(watchdog.ApiError):
            watchdog.request_json("GET", "/repos/mojtaba-arvin/agent-native", "installation-token")
        self.assertEqual(record.call_args.kwargs["status_code"], 403)

    def test_workflows_upload_short_lived_usage_artifacts(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        observer_workflow = (root / ".github/workflows/gateway-target-workflow-observer.yml").read_text()
        watchdog_workflow = (root / ".github/workflows/agent-native-process-watchdog.yml").read_text()
        for workflow in (observer_workflow, watchdog_workflow):
            self.assertIn("actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02", workflow)
            self.assertIn("retention-days: 7", workflow)
            self.assertIn("hashFiles(", workflow)
        self.assertIn("GATEWAY_API_USAGE_FILE: gateway-target-observer-discover-api-usage.json", observer_workflow)
        self.assertIn("GATEWAY_API_USAGE_FILE: agent-native-watchdog-api-usage.json", watchdog_workflow)


if __name__ == "__main__":
    unittest.main()
