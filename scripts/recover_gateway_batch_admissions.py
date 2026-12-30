#!/usr/bin/env python3
"""Recover batch Issues whose opened event was coalesced before durable admission."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway.batch_lifecycle import BATCH_STATE_MARKER, parse_batch_state
from gateway.batch_request import parse_batch_body


API = "https://api.github.com"
BATCH_MARKER = "gateway-batch:v1"
TRUSTED_STATE_AUTHORS = {"github-actions[bot]", "mojtaba-repository-automation[bot]"}


def list_open_issues(token: str, repository: str) -> list[dict]:
    """Read the authoritative bounded REST inventory of open Issues.

    GitHub Search is eventually consistent. An Issue can already be open while
    its body is not yet visible to GraphQL search, so recovery must enumerate
    the open-Issue collection and inspect the exact marker itself.
    """
    issues = []
    for page in range(1, 21):
        request = urllib.request.Request(
            f"{API}/repos/{repository}/issues?state=open&sort=created&direction=asc&per_page=100&page={page}",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": "Bearer " + token,
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "github-agent-gateway-batch-admission-recovery",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                raw = response.read(1_000_001)
                if len(raw) > 1_000_000:
                    raise RuntimeError("batch admission recovery Issue page exceeded its size bound")
                payload = json.loads(raw.decode("utf-8"))
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError, TypeError):
            raise RuntimeError("batch admission recovery open-Issue inventory is unavailable") from None
        if (
            not isinstance(payload, list)
            or len(payload) > 100
            or any(not isinstance(item, dict) for item in payload)
        ):
            raise RuntimeError("batch admission recovery open-Issue inventory is incomplete")
        # The REST Issues collection also includes pull requests. Only actual
        # Issues can carry the durable gateway-batch:v1 envelope.
        issues.extend(item for item in payload if "pull_request" not in item)
        if len(payload) < 100:
            return issues
    raise RuntimeError("batch admission recovery open-Issue inventory exceeds its bounded scan")


def list_comments(token: str, repository: str, issue_number: int) -> list[dict]:
    comments = []
    for page in range(1, 21):
        request = urllib.request.Request(
            f"{API}/repos/{repository}/issues/{issue_number}/comments?per_page=100&page={page}",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": "Bearer " + token,
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "github-agent-gateway-batch-admission-recovery",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                raw = response.read(1_000_001)
                if len(raw) > 1_000_000:
                    raise RuntimeError("batch admission recovery comment page exceeded its size bound")
                payload = json.loads(raw.decode("utf-8"))
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError, TypeError):
            raise RuntimeError("batch admission recovery comment inventory is unavailable") from None
        if not isinstance(payload, list) or len(payload) > 100:
            raise RuntimeError("batch admission recovery comment inventory is incomplete")
        comments.extend(payload)
        if len(payload) < 100:
            return comments
    raise RuntimeError("batch admission recovery comment history exceeds its bound")


def has_trusted_state(issue: dict, comments: list[dict]) -> bool:
    """Return whether a matching trusted admission marker already exists.

    The batch label is deliberately not consulted: an Issue may carry the label
    before its opened event reaches the serialized admission writer.
    """
    number = issue.get("number")
    body = issue.get("body")
    if type(number) is not int or not isinstance(body, str) or not body.startswith(BATCH_MARKER + "\n"):
        raise RuntimeError("batch admission recovery Issue identity is incomplete")
    batch = parse_batch_body(body)
    found = False
    for comment in comments:
        if not isinstance(comment, dict) or not isinstance(comment.get("body"), str):
            raise RuntimeError("batch admission recovery comment inventory is malformed")
        author = comment.get("user")
        login = author.get("login") if isinstance(author, dict) else None
        if login not in TRUSTED_STATE_AUTHORS or not comment["body"].startswith(BATCH_STATE_MARKER):
            continue
        try:
            state = parse_batch_state(comment["body"])
        except (TypeError, ValueError):
            raise RuntimeError("trusted batch admission state marker is malformed") from None
        if (
            state.get("issue_number") != number
            or state.get("batch_id") != batch.batch_id
            or state.get("manifest_digest") != batch.manifest_digest
        ):
            raise RuntimeError("trusted batch admission state marker identity does not match the Issue")
        found = True
    return found


def find_unadmitted_issues(token: str, repository: str, issues: list[dict]) -> list[dict]:
    pending = []
    for issue in issues:
        if not isinstance(issue, dict) or type(issue.get("number")) is not int or not isinstance(issue.get("body"), str):
            raise RuntimeError("batch admission recovery returned an invalid Issue")
        if not issue["body"].startswith(BATCH_MARKER + "\n"):
            continue
        labels = issue.get("labels")
        if isinstance(labels, list):
            # The authoritative REST Issues endpoint returns labels as an array.
            label_nodes = labels
        elif isinstance(labels, dict):
            # Keep compatibility with GraphQL-shaped fixtures and callers.
            label_nodes = labels.get("nodes")
        else:
            label_nodes = None
        if not isinstance(label_nodes, list):
            raise RuntimeError("batch admission recovery label inventory is incomplete")
        has_batch_label = any(
            isinstance(label, dict) and label.get("name") == "gateway-batch"
            for label in label_nodes
        )
        comments = list_comments(token, repository, issue["number"])
        has_state = has_trusted_state(issue, comments)
        if not has_state or not has_batch_label:
            pending.append(issue)
    return pending

def main() -> int:
    token = os.environ.get("GH_TOKEN", "")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if not token or "/" not in repository or not os.environ.get("GATEWAY_APP_TOKEN"):
        raise SystemExit("Gateway batch admission recovery context is incomplete")
    try:
        issues = list_open_issues(token, repository)
        pending = find_unadmitted_issues(token, repository, issues)

        admitted = 0
        rejected = 0
        for issue in pending[:5]:
            completed = subprocess.run(
                [sys.executable, "scripts/admit_gateway_batch_issue.py", "--issue-number", str(issue["number"])],
                cwd=ROOT,
                env=dict(os.environ),
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            if completed.returncode == 0:
                admitted += 1
            else:
                rejected += 1
        print(json.dumps({
            "status": "RECOVERY_SCAN_COMPLETED",
            "candidate_count": len(pending),
            "admitted_count": admitted,
            "rejected_count": rejected,
            "remaining_candidates": max(0, len(pending) - 5),
        }, sort_keys=True))
        return 0
    except (RuntimeError, ValueError, TypeError, OSError, subprocess.TimeoutExpired):
        print("GATEWAY_BATCH_ADMISSION_RECOVERY_FAILED_CLOSED", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
