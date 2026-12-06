"""Fixed-input CLI for the isolated Python/PyPI release workflow."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import sys
from typing import Any

from .privileged import (
    derive_python_release_facts,
    parse_release_request,
    pypi_registry_state,
    release_preview_digest,
)
from .task import TaskError


def _facts():
    root = Path(os.environ.get("GATEWAY_RELEASE_ROOT", "."))
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    lock_bytes = (root / "uv.lock").read_bytes()
    publish_workflow_bytes = (root / ".github/workflows/publish.yml").read_bytes()
    return derive_python_release_facts(pyproject, changelog, lock_bytes, publish_workflow_bytes)


def _request():
    raw = os.environ.get("GATEWAY_REQUEST_BODY_JSON", "")
    try:
        body = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise TaskError("workflow event body is not valid JSON text") from exc
    if not isinstance(body, str):
        raise TaskError("workflow event body must resolve to text")
    return body, parse_release_request(body)


def _preview():
    body, request = _request()
    facts = _facts()
    registry = json.loads(os.environ["GATEWAY_REGISTRY_STATE_JSON"])
    evidence = json.loads(os.environ["GATEWAY_QUALITY_EVIDENCE_JSON"])
    result = release_preview_digest(
        os.environ["GITHUB_REPOSITORY"],
        os.environ["GATEWAY_DEFAULT_BRANCH"],
        os.environ["GATEWAY_DEFAULT_BRANCH_HEAD"],
        request,
        facts,
        registry_state=registry,
        quality_evidence=evidence,
        policy_version=os.environ.get("GATEWAY_POLICY_VERSION", "privileged-policy-v1"),
    )
    return body, request, facts, result


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in {"facts", "registry", "preview", "verify", "tag"}:
        raise SystemExit("usage: python -m gateway.release_cli {facts|registry|preview|verify|tag}")
    command = sys.argv[1]
    if command == "facts":
        facts = _facts()
        output: dict[str, Any] = {
            "package_name": facts.package_name,
            "version": facts.version,
            "tag": facts.tag,
            "changelog_sha256": facts.changelog_sha256,
            "lock_sha256": facts.lock_sha256,
            "publish_workflow_sha256": facts.publish_workflow_sha256,
        }
    elif command == "registry":
        facts = _facts()
        output = pypi_registry_state(facts.package_name, facts.version)
    else:
        body, request, facts, result = _preview()
        expected = os.environ.get("GATEWAY_EXPECTED_DIGEST", "")
        if command in {"verify", "tag"} and result["digest"] != expected:
            raise TaskError("release preview digest changed after approval")
        if command == "preview":
            output = {
                "digest": result["digest"],
                "request_b64": base64.b64encode(body.encode("utf-8")).decode("ascii"),
                "request_id": request.request_id,
                "ref": request.ref,
                "tag": facts.tag,
                "package": facts.package_name,
                "version": facts.version,
                "preview": result["preview"],
            }
        elif command == "tag":
            output = {"tag": facts.tag, "ref": request.ref, "digest": result["digest"]}
        else:
            output = {"verified": True, "digest": result["digest"], "preview": result["preview"]}
    print(json.dumps(output, sort_keys=True, separators=(",", ":"), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (TaskError, OSError, json.JSONDecodeError, KeyError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(2)
