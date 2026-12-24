#!/usr/bin/env python3
"""Validate the repository's canonical issue-linked human branch names."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request

PATTERN = re.compile(
    r"^(main|(feat|fix|test|docs|refactor|perf|ci|build|chore|audit|quality)/"
    r"issue-[1-9][0-9]*(?:-recovery-[1-9][0-9]*)?)$"
)


def valid_name(name: str) -> bool:
    return bool(PATTERN.fullmatch(name))


def issue_is_real(repository: str, number: str, token: str) -> bool:
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repository}/issues/{number}",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        payload = json.load(response)
    return "pull_request" not in payload and payload.get("state") == "open" and isinstance(payload.get("title"), str)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("branch", nargs="?", default=os.environ.get("GITHUB_HEAD_REF", ""))
    parser.add_argument("--check-issue", action="store_true")
    parser.add_argument("--pr-body", default=os.environ.get("GITHUB_PR_BODY", ""))
    args = parser.parse_args()

    if not args.branch or not valid_name(args.branch):
        print("Invalid branch name. Use <type>/issue-<number> with an optional -recovery-<number> suffix.", file=sys.stderr)
        return 1
    if args.branch == "main" or not args.check_issue:
        print(f"Valid branch name: {args.branch}")
        return 0

    match = re.fullmatch(r"(?:feat|fix|test|docs|refactor|perf|ci|build|chore|audit|quality)/issue-([1-9][0-9]*)(?:-recovery-[1-9][0-9]*)?", args.branch)
    if not match:
        print("Expected a task branch linked to an Issue.", file=sys.stderr)
        return 1
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("GITHUB_TOKEN", "")
    if not repository or not token:
        print("GITHUB_REPOSITORY and GITHUB_TOKEN are required for Issue verification.", file=sys.stderr)
        return 2
    number = match.group(1)
    try:
        if not issue_is_real(repository, number, token):
            print(f"#{number} is not a valid Issue in {repository}.", file=sys.stderr)
            return 1
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        print(f"Could not verify Issue #{number}; failing closed: {exc}", file=sys.stderr)
        return 2
    if not re.search(rf"(?<![0-9])#{re.escape(number)}(?![0-9])", args.pr_body):
        print(f"PR body must reference the linked Issue #{number} (for example: Closes #{number}).", file=sys.stderr)
        return 1
    print(f"Valid branch and Issue linkage: {args.branch} -> #{number}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
