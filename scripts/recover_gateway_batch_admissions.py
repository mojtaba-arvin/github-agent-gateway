#!/usr/bin/env python3
"""Recover batch Issues whose opened event was coalesced before durable admission."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request


API = "https://api.github.com"
BATCH_LABEL = "gateway-batch"
BATCH_MARKER = "gateway-batch:v1"


def graphql(token: str, repository: str) -> list[dict]:
    query = f'repo:{repository} is:issue is:open in:body "{BATCH_MARKER}" sort:created-asc'
    document = """
    query($query: String!) {
      search(query: $query, type: ISSUE, first: 100) {
        issueCount
        nodes {
          ... on Issue {
            number
            body
            labels(first: 100) { nodes { name } }
          }
        }
      }
    }
    """
    payload = json.dumps({"query": document, "variables": {"query": query}}).encode("utf-8")
    request = urllib.request.Request(
        API + "/graphql",
        data=payload,
        method="POST",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "github-agent-gateway-batch-admission-recovery",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read(1_000_001)
            if len(raw) > 1_000_000:
                raise RuntimeError("batch admission recovery search exceeded its size bound")
            result = json.loads(raw.decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError, TypeError):
        raise RuntimeError("batch admission recovery search is unavailable") from None
    if not isinstance(result, dict) or result.get("errors"):
        raise RuntimeError("batch admission recovery search is unavailable")
    data = result.get("data")
    search = data.get("search") if isinstance(data, dict) else None
    nodes = search.get("nodes") if isinstance(search, dict) else None
    count = search.get("issueCount") if isinstance(search, dict) else None
    if type(count) is not int or count < 0 or count > 100 or not isinstance(nodes, list) or len(nodes) != count:
        raise RuntimeError("batch admission recovery search is incomplete")
    return nodes


def main() -> int:
    token = os.environ.get("GH_TOKEN", "")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if not token or "/" not in repository or not os.environ.get("GATEWAY_APP_TOKEN"):
        raise SystemExit("Gateway batch admission recovery context is incomplete")
    try:
        issues = graphql(token, repository)
        pending = []
        for issue in issues:
            if not isinstance(issue, dict) or type(issue.get("number")) is not int or not isinstance(issue.get("body"), str):
                raise RuntimeError("batch admission recovery returned an invalid Issue")
            if not issue["body"].startswith(BATCH_MARKER + "\n"):
                continue
            labels = issue.get("labels")
            label_nodes = labels.get("nodes") if isinstance(labels, dict) else None
            if not isinstance(label_nodes, list):
                raise RuntimeError("batch admission recovery label inventory is incomplete")
            if any(isinstance(label, dict) and label.get("name") == BATCH_LABEL for label in label_nodes):
                continue
            pending.append(issue)

        admitted = 0
        rejected = 0
        for issue in pending[:5]:
            completed = subprocess.run(
                [sys.executable, "scripts/admit_gateway_batch_issue.py", "--issue-number", str(issue["number"])],
                cwd=os.getcwd(),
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
