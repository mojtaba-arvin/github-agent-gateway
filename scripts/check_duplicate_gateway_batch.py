#!/usr/bin/env python3
"""Reject a reused Gateway batch ID using one exact GraphQL search window."""
from __future__ import annotations

import argparse
import json
import os
import urllib.error
import urllib.request

from gateway.batch_request import parse_batch_body


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--issue-number", required=True, type=int)
    args = parser.parse_args()
    token = os.environ.get("GH_TOKEN", "")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if not token or "/" not in repository or args.issue_number <= 0:
        raise SystemExit("Gateway batch duplicate-check context is incomplete")
    query = f'repo:{repository} is:issue in:body "{args.batch_id}"'
    graphql = """
    query($query: String!) {
      search(query: $query, type: ISSUE, first: 100) {
        issueCount
        nodes {
          ... on Issue {
            number
            body
          }
        }
      }
      rateLimit { cost remaining resetAt }
    }
    """
    payload = json.dumps({
        "query": graphql,
        "variables": {"query": query},
    }).encode("utf-8")
    request = urllib.request.Request(
        "https://api.github.com/graphql",
        data=payload,
        method="POST",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "github-agent-gateway-batch-duplicate-check",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read(1_000_001)
            if len(raw) > 1_000_000:
                raise SystemExit("Gateway batch duplicate-check response exceeded its size limit")
            result = json.loads(raw.decode("utf-8"))
    except SystemExit:
        raise
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError, TypeError):
        raise SystemExit("Gateway batch duplicate check is unavailable; admission is withheld") from None
    if not isinstance(result, dict) or result.get("errors"):
        raise SystemExit("Gateway batch duplicate check is unavailable; admission is withheld")
    data = result.get("data")
    search = data.get("search") if isinstance(data, dict) else None
    nodes = search.get("nodes") if isinstance(search, dict) else None
    count = search.get("issueCount") if isinstance(search, dict) else None
    if type(count) is not int or count < 0 or count > 100 or not isinstance(nodes, list):
        raise SystemExit("Gateway batch duplicate search is incomplete; admission is withheld")
    for item in nodes:
        if not isinstance(item, dict) or type(item.get("number")) is not int or not isinstance(item.get("body"), str):
            raise SystemExit("Gateway batch duplicate search returned an incomplete Issue identity")
        if item["number"] == args.issue_number:
            continue
        if not item["body"].startswith("gateway-batch:v1\n"):
            continue
        try:
            batch = parse_batch_body(item["body"])
        except (TypeError, ValueError):
            raise SystemExit("An existing batch envelope cannot be reconciled; admission is withheld")

        if batch.batch_id == args.batch_id:
            raise SystemExit("Gateway batch ID is already bound to another Issue")
    if len(nodes) != count:
        raise SystemExit("Gateway batch duplicate search did not return its complete result set")
    print("Gateway batch ID is unique within the repository.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
