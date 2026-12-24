#!/usr/bin/env python3
"""Fail-closed guard against replacing a reusable PR for the same Issue."""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

CLOSING_REFERENCE = re.compile(
    r"(?im)^\s*(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+"
    r"(?:(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+))?#(?P<number>[0-9]+)\b"
)
SUPERSEDES_REFERENCE = re.compile(r"(?im)^\s*Supersedes:\s*#([0-9]+)\s*$")
SUPERSESSION_REASON = re.compile(r"(?im)^\s*Supersession reason:\s*(\S.*)$")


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


def linked_issue_numbers(body: str, repository: str) -> list[int]:
    owner, name = repository.split("/", 1)
    numbers = set()
    for match in CLOSING_REFERENCE.finditer(body):
        if match.group("owner") and (
            match.group("owner").casefold() != owner.casefold()
            or match.group("repo").casefold() != name.casefold()
        ):
            continue
        numbers.add(int(match.group("number")))
    return sorted(numbers)


def supersession_is_explicit(body: str, previous_pr: int) -> bool:
    superseded = {int(value) for value in SUPERSEDES_REFERENCE.findall(body)}
    return previous_pr in superseded and bool(SUPERSESSION_REASON.search(body))


def timeline_pull_request_numbers(repository: str, issue_number: int, token: str) -> list[int]:
    numbers = set()
    page = 1
    while True:
        query = urllib.parse.urlencode({"per_page": 100, "page": page})
        url = (
            f"https://api.github.com/repos/{repository}/issues/{issue_number}/timeline?"
            f"{query}"
        )
        events = api_get(url, token)
        if not isinstance(events, list):
            raise ValueError(f"Issue #{issue_number} timeline page {page} is not a list")
        for event in events:
            if not isinstance(event, dict) or event.get("event") != "cross-referenced":
                continue
            source = event.get("source")
            source_issue = source.get("issue") if isinstance(source, dict) else None
            if not isinstance(source_issue, dict) or not isinstance(source_issue.get("pull_request"), dict):
                continue
            number = source_issue.get("number")
            if isinstance(number, int) and number > 0:
                numbers.add(number)
        if len(events) < 100:
            break
        page += 1
        if page > 100:
            raise ValueError(f"Issue #{issue_number} timeline exceeded 100 pages")
    return sorted(numbers)


def branch_exists(repository: str, branch: str, token: str) -> bool:
    encoded = urllib.parse.quote(branch, safe="")
    url = f"https://api.github.com/repos/{repository}/git/ref/heads/{encoded}"
    try:
        payload = api_get(url, token)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise
    if not isinstance(payload, dict) or not isinstance(payload.get("object"), dict):
        raise ValueError(f"Git ref response for {branch} is malformed")
    return True


def continuity_failures(event: dict, repository: str, token: str) -> list[str]:
    current = event.get("pull_request")
    if not isinstance(current, dict):
        raise ValueError("pull_request is missing from the event payload")
    current_number = current.get("number")
    current_head = current.get("head")
    current_sha = current_head.get("sha") if isinstance(current_head, dict) else None
    current_body = current.get("body") or ""
    if not isinstance(current_number, int) or not isinstance(current_sha, str):
        raise ValueError("current PR number or head SHA is missing")

    failures = []
    for issue_number in linked_issue_numbers(current_body, repository):
        for previous_number in timeline_pull_request_numbers(repository, issue_number, token):
            if previous_number == current_number:
                continue
            previous = api_get(
                f"https://api.github.com/repos/{repository}/pulls/{previous_number}",
                token,
            )
            if not isinstance(previous, dict) or previous.get("number") != previous_number:
                raise ValueError(f"PR #{previous_number} response is malformed")
            if "merged_at" not in previous:
                raise ValueError(f"PR #{previous_number} merge state is unavailable")
            if previous.get("merged_at") is not None:
                continue

            previous_head = previous.get("head")
            if not isinstance(previous_head, dict):
                raise ValueError(f"PR #{previous_number} head metadata is unavailable")
            previous_sha = previous_head.get("sha")
            previous_branch = previous_head.get("ref")
            if not isinstance(previous_sha, str) or not isinstance(previous_branch, str):
                raise ValueError(f"PR #{previous_number} head SHA or branch is unavailable")

            if previous_sha == current_sha:
                failures.append(
                    f"PR #{current_number} duplicates the exact head SHA of unmerged PR "
                    f"#{previous_number}. Reuse/reopen the original PR instead of creating "
                    "another PR for identical code."
                )
                continue

            if previous.get("state") == "open":
                failures.append(
                    f"PR #{previous_number} is already open for linked Issue #{issue_number}. "
                    f"Continue on {previous_branch} and update PR #{previous_number}; "
                    "do not create a parallel PR."
                )
                continue
            if previous.get("state") != "closed":
                raise ValueError(f"PR #{previous_number} has an unknown state")

            exists = branch_exists(repository, previous_branch, token)
            if supersession_is_explicit(current_body, previous_number):
                continue
            if exists:
                failures.append(
                    f"Unmerged PR #{previous_number} for Issue #{issue_number} is closed, "
                    f"but its branch {previous_branch} still exists. Reopen that PR and push "
                    "the correction to the same branch. A replacement requires an explicit "
                    "'Supersedes: #NUMBER' and 'Supersession reason: ...' in this PR body."
                )
            else:
                failures.append(
                    f"Unmerged PR #{previous_number} for Issue #{issue_number} was replaced "
                    "without an explicit technical reason. Add 'Supersedes: "
                    f"#{previous_number}' and a non-empty 'Supersession reason: ...' to "
                    "document why its branch cannot be continued."
                )
    return failures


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
        failures = continuity_failures(event, repository, token)
        if failures:
            print("\n".join(failures), file=sys.stderr)
            return 1
        current = event.get("pull_request") or {}
        print(
            f"PR continuity validated for #{current.get('number')}: "
            "no reusable unmerged predecessor was found."
        )
        return 0
    except (OSError, ValueError, KeyError, TypeError, urllib.error.URLError) as exc:
        print(f"PR continuity could not be verified; failing closed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
