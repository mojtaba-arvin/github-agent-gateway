"""Fixed-input CLI used only by the isolated metadata-admin workflow template."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import sys
from typing import Any

from .privileged import metadata_preview, parse_metadata_request
from .task import TaskError


def _request() -> tuple[str, Any]:
    raw = os.environ.get("GATEWAY_REQUEST_BODY_JSON", "")
    try:
        body = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise TaskError("workflow event body is not valid JSON text") from exc
    if not isinstance(body, str):
        raise TaskError("workflow event body must resolve to text")
    return body, parse_metadata_request(body)


def _current() -> dict[str, Any]:
    path = os.environ.get("GATEWAY_CURRENT_METADATA_PATH")
    if not path:
        raise TaskError("current metadata path is required")
    current = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(current, dict) or set(current) != {"description", "topics"}:
        raise TaskError("current metadata snapshot has an invalid shape")
    return current


def _preview(body: str, request: Any, current: dict[str, Any]) -> dict[str, Any]:
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    return metadata_preview(
        repository, current["description"], current["topics"], request,
        policy_version=os.environ.get("GATEWAY_POLICY_VERSION", "privileged-policy-v1"),
    )


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in {"preview", "apply-payload", "verify"}:
        raise SystemExit("usage: python -m gateway.metadata_cli {preview|apply-payload|verify}")
    command = sys.argv[1]
    body, request = _request()
    current = _current()
    result = _preview(body, request, current)
    expected = os.environ.get("GATEWAY_EXPECTED_DIGEST", "")
    if command in {"apply-payload", "verify"} and result["digest"] != expected:
        raise TaskError("metadata preview digest changed after approval")
    if command == "preview":
        encoded = base64.b64encode(body.encode("utf-8")).decode("ascii")
        output = {"digest": result["digest"], "request_b64": encoded, "preview": result["preview"]}
    elif command == "apply-payload":
        output = {
            "description_present": request.description_present,
            "topics_present": request.topics_present,
            "description_payload": {"description": request.description} if request.description_present else None,
            "topics_payload": {"names": list(request.topics or ())} if request.topics_present else None,
            "expected_after": result["preview"]["after"],
        }
    else:
        after_path = os.environ.get("GATEWAY_AFTER_METADATA_PATH")
        if not after_path:
            raise TaskError("read-back metadata path is required")
        after = json.loads(Path(after_path).read_text(encoding="utf-8"))
        if after != result["preview"]["after"]:
            raise TaskError("metadata read-back does not match the approved after-state")
        output = {"verified": True, "digest": result["digest"], "after": after}
    print(json.dumps(output, sort_keys=True, separators=(",", ":"), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (TaskError, OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(2)
