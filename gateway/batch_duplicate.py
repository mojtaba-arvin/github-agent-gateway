"""Exact, fail-closed duplicate detection for durable Gateway batch IDs."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any


class BatchDuplicateCheckError(ValueError):
    """The repository-wide batch identity lookup is incomplete or unavailable."""


def assert_unique_batch_id(
    token: str,
    repository: str,
    batch_id: str,
    current_issue_number: int,
    *,
    opener: Any = urllib.request.urlopen,
) -> None:
    if not isinstance(token, str) or not token or not isinstance(repository, str) or "/" not in repository:
        raise BatchDuplicateCheckError("batch duplicate-check credentials are incomplete")
    if not isinstance(batch_id, str) or not batch_id or type(current_issue_number) is not int or current_issue_number <= 0:
        raise BatchDuplicateCheckError("batch duplicate-check identity is invalid")
    query = f'repo:{repository} is:issue in:body "{batch_id}"'
    graphql = """
    query($query: String!) {
      search(query: $query, type: ISSUE, first: 100) {
        issueCount
        nodes { ... on Issue { number body } }
      }
      rateLimit { cost remaining }
    }
    """
    payload = json.dumps({"query": graphql, "variables": {"query": query}}).encode("utf-8")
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
        with opener(request, timeout=20) as response:
            raw = response.read(1_000_001)
            if len(raw) > 1_000_000:
                raise BatchDuplicateCheckError("batch duplicate-check response exceeded its size limit")
            document = json.loads(raw.decode("utf-8"))
    except BatchDuplicateCheckError:
        raise
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError, TypeError) as exc:
        raise BatchDuplicateCheckError("batch duplicate lookup is unavailable") from exc
    if not isinstance(document, dict) or document.get("errors"):
        raise BatchDuplicateCheckError("batch duplicate lookup is unavailable")
    data = document.get("data")
    search = data.get("search") if isinstance(data, dict) else None
    nodes = search.get("nodes") if isinstance(search, dict) else None
    count = search.get("issueCount") if isinstance(search, dict) else None
    if type(count) is not int or not 0 <= count <= 100 or not isinstance(nodes, list) or len(nodes) != count:
        raise BatchDuplicateCheckError("batch duplicate lookup is incomplete")
    from .batch_request import BATCH_MARKER, parse_batch_body
    for item in nodes:
        if not isinstance(item, dict) or type(item.get("number")) is not int or not isinstance(item.get("body"), str):
            raise BatchDuplicateCheckError("batch duplicate lookup returned an incomplete Issue identity")
        if item["number"] == current_issue_number:
            continue
        if not item["body"].startswith(BATCH_MARKER + "\n"):
            continue
        try:
            existing = parse_batch_body(item["body"])
        except (TypeError, ValueError) as exc:
            raise BatchDuplicateCheckError("an existing batch envelope cannot be reconciled") from exc
        if existing.batch_id == batch_id:
            raise BatchDuplicateCheckError("batch ID is already bound to another Issue")
