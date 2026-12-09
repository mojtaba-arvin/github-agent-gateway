"""Submit a validated Gateway Protocol v1 request after instance qualification.

Authentication stays with the caller's GitHub CLI session. No token is copied into
the request body, passed to the Gateway executor, or printed by this adapter.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from .api_contract import MARKER
from .instance import discover_gateway_instance
from .protocol import parse_protocol_payload
from .task import TaskError


def submit_protocol_issue(
    payload_text: str,
    gateway_repository: str | None,
    *,
    instance_config: dict[str, Any] | None = None,
    gateway_token: str | None = None,
    target_app_token: str | None = None,
) -> str:
    request = parse_protocol_payload(payload_text)
    if not isinstance(instance_config, dict):
        raise TaskError("GATEWAY_INSTANCE_UNCONFIGURED: provide the operator-selected instance config")
    configured_locator = instance_config.get("gateway_repository")
    if gateway_repository is not None and gateway_repository != configured_locator:
        raise TaskError("GATEWAY_IDENTITY_MISMATCH: CLI locator differs from operator configuration")

    auth = subprocess.run(
        ["gh", "auth", "status", "--hostname", "github.com"],
        capture_output=True, text=True, timeout=15, check=False,
    )
    if auth.returncode != 0:
        raise TaskError("GitHub CLI is not authenticated for github.com")

    discovery_token = gateway_token or os.environ.get("GATEWAY_DISCOVERY_TOKEN") or os.environ.get("GH_TOKEN")
    if not discovery_token:
        token_result = subprocess.run(
            ["gh", "auth", "token", "--hostname", "github.com"],
            capture_output=True, text=True, timeout=15, check=False,
        )
        if token_result.returncode != 0 or not token_result.stdout.strip():
            raise TaskError("GATEWAY_INSTANCE_NOT_FOUND: GitHub CLI could not provide an authenticated discovery token")
        discovery_token = token_result.stdout.strip()

    app_token = target_app_token or os.environ.get("GATEWAY_TARGET_APP_TOKEN") or os.environ.get("GH_APP_TOKEN")
    qualification = discover_gateway_instance(
        instance_config,
        request.repository,
        gateway_token=discovery_token,
        target_app_token=app_token,
        required_permissions=request.permissions,
    )
    if qualification.get("qualified") is not True:
        status = qualification.get("status", "GATEWAY_INSTANCE_NOT_FOUND")
        message = qualification.get("message", "Gateway instance qualification failed")
        raise TaskError(f"{status}: {message}")

    qualified_repository = qualification["gateway"]["repository"]
    title = f"[Gateway Protocol] {request.operation} {request.request_id}"
    body = MARKER + "\\n" + payload_text.strip()
    created = subprocess.run(
        ["gh", "issue", "create", "--repo", qualified_repository, "--title", title, "--body", body],
        capture_output=True, text=True, timeout=30, check=False,
    )
    if created.returncode != 0:
        raise TaskError("GitHub CLI could not submit the Gateway request Issue")
    issue_url = created.stdout.strip()
    expected_prefix = f"https://github.com/{qualified_repository}/issues/"
    if not issue_url.startswith(expected_prefix) or not re.fullmatch(re.escape(expected_prefix) + r"[1-9][0-9]*", issue_url):
        raise TaskError("GitHub CLI returned an unexpected Issue URL")
    return issue_url


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instance-config", required=True, help="Operator-selected Gateway instance JSON")
    parser.add_argument("--gateway-repository", help="Deprecated compatibility assertion; must match operator config")
    args = parser.parse_args(argv)
    try:
        instance_config = json.loads(Path(args.instance_config).read_text(encoding="utf-8"))
        payload_text = sys.stdin.read()
        issue_url = submit_protocol_issue(
            payload_text,
            args.gateway_repository,
            instance_config=instance_config,
        )
    except (OSError, json.JSONDecodeError, TaskError, TypeError, subprocess.TimeoutExpired) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(issue_url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
