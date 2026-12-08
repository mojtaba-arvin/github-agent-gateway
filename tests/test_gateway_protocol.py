from __future__ import annotations

import json
import unittest

from gateway.protocol import (
    PROTOCOL_VERSION,
    build_protocol_result,
    parse_protocol_payload,
    serialize_protocol_payload,
)
from gateway.task import TaskError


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

    def test_result_rejects_mismatched_operation_or_unknown_status(self):
        request = parse_protocol_payload(json.dumps(PAYLOAD))
        with self.assertRaises(TaskError):
            build_protocol_result(request, {"operation": "rest.labels.list", "status": "ok"})
        with self.assertRaises(TaskError):
            build_protocol_result(request, {"operation": request.operation, "status": "unknown"})


if __name__ == "__main__":
    unittest.main()
