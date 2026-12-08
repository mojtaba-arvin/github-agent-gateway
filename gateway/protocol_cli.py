"""Submit a validated Gateway Protocol v1 request through GitHub Issues.

Authentication stays with the caller's GitHub CLI session. No token is copied into
the request body, passed to the Gateway executor, or printed by this adapter.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys

from .api_contract import MARKER, REPOSITORY_RE
from .protocol import parse_protocol_payload
from .task import TaskError


def submit_protocol_issue(payload_text: str, gateway_repository: str) -> str:
    request = parse_protocol_payload(payload_text)
    if not isinstance(gateway_repository, str) or not REPOSITORY_RE.fullmatch(gateway_repository):
        raise TaskError("gateway repository must use owner/repository form")

    auth = subprocess.run(
        ["gh", "auth", "status", "--hostname", "github.com"],
        capture_output=True, text=True, timeout=15, check=False,
    )
    if auth.returncode != 0:
        raise TaskError("GitHub CLI is not authenticated for github.com")

    title = f"[Gateway Protocol] {request.operation} {request.request_id}"
    body = MARKER + "\\n" + payload_text.strip()
    created = subprocess.run(
        ["gh", "issue", "create", "--repo", gateway_repository, "--title", title, "--body", body],
        capture_output=True, text=True, timeout=30, check=False,
    )
    if created.returncode != 0:
        raise TaskError("GitHub CLI could not submit the Gateway request Issue")
    issue_url = created.stdout.strip()
    expected_prefix = f"https://github.com/{gateway_repository}/issues/"
    if not issue_url.startswith(expected_prefix) or not re.fullmatch(re.escape(expected_prefix) + r"[1-9][0-9]*", issue_url):
        raise TaskError("GitHub CLI returned an unexpected Issue URL")
    return issue_url


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gateway-repository", required=True, help="Gateway repository in owner/name form")
    args = parser.parse_args(argv)
    try:
        payload_text = sys.stdin.read()
        issue_url = submit_protocol_issue(payload_text, args.gateway_repository)
    except (TaskError, OSError, subprocess.TimeoutExpired) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(issue_url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
