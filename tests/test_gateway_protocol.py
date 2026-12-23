from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from gateway.protocol import (
    PROTOCOL_VERSION,
    build_protocol_result,
    parse_protocol_payload,
    serialize_protocol_payload,
)
from gateway.task import TaskError
from gateway.protocol_cli import submit_protocol_issue


PAYLOAD = {
    "schema_version": 1,
    "request_id": "protocol-test-request-0001",
    "operation": "rest.deployments.list",
    "target": {"repository": "example-org/example-repo"},
    "params": {},
}


class GatewayProtocolTests(unittest.TestCase):
    def test_raw_json_payload_parses_without_issue_marker(self):
        request = parse_protocol_payload(json.dumps(PAYLOAD))
        self.assertEqual(request.operation, "rest.deployments.list")
        self.assertEqual(request.repository, "example-org/example-repo")

    def test_serialize_round_trip_preserves_protocol_request(self):
        serialized = serialize_protocol_payload(PAYLOAD)
        self.assertNotIn("gateway-request:v1", serialized)
        request = parse_protocol_payload(serialized)
        self.assertEqual(request.request_id, PAYLOAD["request_id"])

    def test_transport_identity_cannot_be_supplied_by_request(self):
        payload = {**PAYLOAD, "actor_id": 123}
        with self.assertRaises(TaskError):
            parse_protocol_payload(json.dumps(payload))

    def test_duplicate_json_keys_are_rejected(self):
        raw = '{"schema_version":1,"request_id":"protocol-test-request-0001","request_id":"other","operation":"rest.deployments.list","target":{"repository":"example-org/example-repo"},"params":{}}'
        with self.assertRaises(TaskError):
            parse_protocol_payload(raw)

    def test_result_envelope_is_versioned_and_preserves_partial_status(self):
        request = parse_protocol_payload(json.dumps(PAYLOAD))
        result = build_protocol_result(request, {
            "operation": request.operation,
            "status": "partial",
            "data": {"data": None, "errors": [{"message": "partial"}]},
        })
        self.assertEqual(result["protocol_version"], PROTOCOL_VERSION)
        self.assertEqual(result["request_id"], request.request_id)
        self.assertEqual(result["repository"], request.repository)
        self.assertEqual(result["capability_id"], "GH-010")
        self.assertEqual(result["status"], "partial")

    @patch("gateway.protocol_cli.discover_gateway_instance")
    @patch("gateway.protocol_cli.subprocess.run")
    def test_github_cli_adapter_qualifies_instance_before_creating_issue(self, run, discover):
        from subprocess import CompletedProcess
        run.side_effect = [
            CompletedProcess(args=["gh"], returncode=0, stdout="", stderr=""),
            CompletedProcess(args=["gh"], returncode=0,
                stdout="https://github.com/example-org/gateway/issues/42\n", stderr=""),
        ]
        discover.return_value = {
            "qualified": True,
            "gateway": {"repository": "example-org/gateway"},
        }
        config = {"schema_version": 1, "gateway_repository": "example-org/gateway"}
        url = submit_protocol_issue(
            json.dumps(PAYLOAD), "example-org/gateway",
            instance_config=config, gateway_token="user-token", target_app_token="app-token",
        )
        self.assertEqual(url, "https://github.com/example-org/gateway/issues/42")
        self.assertEqual(run.call_count, 2)
        auth_command = run.call_args_list[0].args[0]
        issue_command = run.call_args_list[1].args[0]
        self.assertEqual(auth_command, ["gh", "auth", "status", "--hostname", "github.com"])
        self.assertEqual(issue_command[:4], ["gh", "issue", "create", "--repo"])
        self.assertEqual(issue_command[4], "example-org/gateway")
        self.assertIn("gateway-request:v1\n", issue_command[-1])
        self.assertNotIn("Authorization", issue_command[-1])
        discover.assert_called_once()
        self.assertEqual(discover.call_args.args[1], PAYLOAD["target"]["repository"])
        self.assertEqual(discover.call_args.kwargs["required_permissions"], parse_protocol_payload(json.dumps(PAYLOAD)).permissions)

    @patch("gateway.protocol_cli.discover_gateway_instance")
    @patch("gateway.protocol_cli.subprocess.run")
    def test_github_cli_adapter_rejects_missing_operator_config_before_auth(self, run, discover):
        with self.assertRaisesRegex(TaskError, "GATEWAY_INSTANCE_UNCONFIGURED"):
            submit_protocol_issue(json.dumps(PAYLOAD), "example-org/gateway")
        run.assert_not_called()
        discover.assert_not_called()

    @patch("gateway.protocol_cli.discover_gateway_instance")
    @patch("gateway.protocol_cli.subprocess.run")
    def test_github_cli_adapter_stops_when_local_auth_is_missing(self, run, discover):
        from subprocess import CompletedProcess
        run.return_value = CompletedProcess(args=["gh"], returncode=1, stdout="", stderr="not logged in")
        with self.assertRaisesRegex(TaskError, "not authenticated"):
            submit_protocol_issue(
                json.dumps(PAYLOAD), "example-org/gateway",
                instance_config={"gateway_repository": "example-org/gateway"},
            )
        self.assertEqual(run.call_count, 1)
        discover.assert_not_called()

    def test_result_envelope_preserves_unmatched_dispatch_as_nonterminal(self):
        request = parse_protocol_payload(json.dumps({
            **PAYLOAD,
            "operation": "workflow.dispatch",
            "params": {"workflow": "ci.yml", "ref": "main", "inputs": {}, "request_id_input": "gateway_request_id"},
        }))
        result = build_protocol_result(request, {
            "operation": request.operation,
            "status": "dispatched_unmatched",
            "data": {"workflow_id": 123, "ref": "main"},
            "warning": "Dispatch accepted but no correlated run appeared yet.",
        })
        self.assertEqual(result["status"], "dispatched_unmatched")
        self.assertEqual(result["request_id"], request.request_id)
        self.assertEqual(result["data"]["workflow_id"], 123)
        self.assertIn("no correlated run", result["warning"])

    def test_result_envelope_preserves_unconfirmed_mutation_as_nonterminal(self):
        request = parse_protocol_payload(json.dumps(PAYLOAD))
        result = build_protocol_result(request, {
            "operation": request.operation,
            "status": "result_unconfirmed",
            "data": {"retry_authorized": False, "outcome": "readback_pending"},
            "warning": "Do not replay; reconcile the exact target resource read-only.",
        })
        self.assertEqual(result["status"], "result_unconfirmed")
        self.assertEqual(result["request_id"], request.request_id)
        self.assertEqual(result["repository"], request.repository)
        self.assertFalse(result["data"]["retry_authorized"])
        self.assertIn("Do not replay", result["warning"])

    def test_result_envelope_accepts_explicit_cancellation(self):
        request = parse_protocol_payload(json.dumps(PAYLOAD))
        result = build_protocol_result(request, {
            "operation": request.operation,
            "status": "cancelled",
            "data": {"reason": "operator_requested"},
        })
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["request_id"], request.request_id)

    def test_result_rejects_mismatched_operation_or_unknown_status(self):
        request = parse_protocol_payload(json.dumps(PAYLOAD))
        with self.assertRaises(TaskError):
            build_protocol_result(request, {"operation": "rest.labels.list", "status": "ok"})
        with self.assertRaises(TaskError):
            build_protocol_result(request, {"operation": request.operation, "status": "unknown"})


if __name__ == "__main__":
    unittest.main()
