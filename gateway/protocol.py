"""Transport-neutral request and response envelope helpers for Gateway consumers."""
from __future__ import annotations

import json
from typing import Any

from .api_contract import GatewayRequest, MARKER, MAX_BODY_BYTES, parse_request
from .task import TaskError

PROTOCOL_VERSION = 1


def parse_protocol_payload(payload_text: str) -> GatewayRequest:
    """Parse the raw JSON protocol payload without an Issue Inbox marker."""
    if not isinstance(payload_text, str):
        raise TaskError("Gateway protocol payload must be JSON text")
    if len(payload_text.encode("utf-8")) + len(MARKER.encode("utf-8")) + 1 > MAX_BODY_BYTES:
        raise TaskError("Gateway protocol payload exceeds the maximum size")
    return parse_request(MARKER + "\n" + payload_text)


def serialize_protocol_payload(payload: dict[str, Any]) -> str:
    """Serialize and validate a protocol request object for any transport adapter."""
    if not isinstance(payload, dict):
        raise TaskError("Gateway protocol request must be an object")
    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    parse_protocol_payload(serialized)
    return serialized


def build_protocol_result(request: GatewayRequest, result: dict[str, Any]) -> dict[str, Any]:
    """Attach the stable protocol envelope to an executor result."""
    if not isinstance(result, dict) or result.get("operation") != request.operation:
        raise TaskError("executor result does not match the Gateway protocol request")
    status = result.get("status")
    if status not in {"ok", "dispatched", "already_dispatched", "dispatched_unmatched", "result_unconfirmed", "partial", "error", "cancelled"}:
        raise TaskError("executor returned an unsupported Gateway protocol result status")
    return {
        **result,
        "protocol_version": PROTOCOL_VERSION,
        "request_id": request.request_id,
        "repository": request.repository,
        "capability_id": request.spec.capability_id,
    }
