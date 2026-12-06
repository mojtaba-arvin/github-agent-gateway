#!/usr/bin/env python3
"""Fail-closed validation of a PR title and every commit subject."""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

from check_commit_message import validate


def api_get(url: str, token: str):
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def main() -> int:
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    repository = os.environ.get("GITHUB_REPOSITORY")
    token = os.environ.get("GITHUB_TOKEN")
    if not event_path or not repository or not token:
        print("Missing GitHub event, repository, or token context; failing closed.", file=sys.stderr)
        return 2
    try:
        with open(event_path, encoding="utf-8") as handle:
            event = json.load(handle)
        pr = event.get("pull_request") or {}
        number = pr.get("number")
        title = pr.get("title")
        if not isinstance(number, int) or not isinstance(title, str):
            raise ValueError("pull_request number/title missing from event payload")
        failures = []
        for error in validate(title):
            failures.append(f"PR title: {error}")
        page = 1
        total = 0
        while True:
            query = urllib.parse.urlencode({"per_page": 100, "page": page})
            url = f"https://api.github.com/repos/{repository}/pulls/{number}/commits?{query}"
            commits = api_get(url, token)
            if not isinstance(commits, list):
                raise ValueError(f"commit page {page} is not a list")
            if not commits:
                break
            for item in commits:
                message = item.get("commit", {}).get("message")
                sha = item.get("sha", "UNKNOWN")
                if not isinstance(message, str) or not message:
                    raise ValueError(f"commit {sha} has no message")
                total += 1
                parents = item.get("parents", [])
                is_git_merge = message.splitlines()[0].startswith("Merge ") and isinstance(parents, list) and len(parents) >= 2
                for error in validate(message, allow_merge=is_git_merge):
                    failures.append(f"{sha}: {error}")
            if len(commits) < 100:
                break
            page += 1
            if page > 100:
                raise ValueError("pagination exceeded 100 pages; completeness cannot be proven")
        if total == 0:
            raise ValueError("GitHub returned no PR commits; completeness cannot be proven")
        if failures:
            print("\n".join(failures), file=sys.stderr)
            return 1
        print(f"Validated PR title and all {total} commit subjects.")
        return 0
    except (OSError, ValueError, KeyError, TypeError, urllib.error.URLError) as exc:
        print(f"PR commit validation could not complete; failing closed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
