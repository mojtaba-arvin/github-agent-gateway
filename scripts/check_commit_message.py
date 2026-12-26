#!/usr/bin/env python3
"""Validate commit messages against the repository's Conventional Commit policy."""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

TYPES = {"feat", "fix", "docs", "test", "refactor", "perf", "build", "ci", "chore", "revert"}
HEADER = re.compile(
    r"^(?P<type>feat|fix|docs|test|refactor|perf|build|ci|chore|revert)"
    r"(?:\((?P<scope>[a-z0-9]+(?:-[a-z0-9]+)*)\))?"
    r"(?P<breaking>!)?: (?P<summary>[a-z0-9][a-z0-9 ,:'\"/()+=_-]*)$"
)
GENERIC = {"updates", "update", "work", "misc", "fix stuff", "wip", "changes", "various updates"}


def validate(message: str, *, allow_merge: bool = False) -> list[str]:
    errors: list[str] = []
    normalized = message.replace("\r\n", "\n").strip("\n")
    if not normalized.strip():
        return ["message is empty"]
    lines = normalized.split("\n")
    subject = lines[0]
    if subject.startswith("Merge ") and allow_merge:
        return []  # Narrow Git-generated merge-commit exception.
    if len(subject) > 100:
        errors.append("subject exceeds 100 characters")
    # Preserve the canonical capitalization of approved product and platform names.
    validation_subject = (subject.replace("GitHub", "github").replace("API", "api").replace("Gateway", "gateway")
                          .replace("GraphQL", "graphql").replace("Actions", "actions").replace("HTTP", "http")
                          .replace("PR", "pr").replace("Python", "python").replace("Bootstrap", "bootstrap"))
    match = HEADER.fullmatch(validation_subject)
    if not match:
        errors.append("subject must use type(optional-kebab-scope): lowercase summary")
    else:
        summary = match.group("summary")
        if summary in GENERIC:
            errors.append("subject summary is too vague")
        if summary.endswith("."):
            errors.append("subject must not end with a period")
        if match.group("breaking") and not re.search(r"(?m)^BREAKING CHANGE: .+\S.*$", normalized):
            errors.append("a ! breaking marker requires a non-empty BREAKING CHANGE: footer")
    for line in lines[1:]:
        if line.startswith("BREAKING CHANGE:") and not line.partition(":")[2].strip():
            errors.append("BREAKING CHANGE: footer must be non-empty")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--message")
    group.add_argument("--file", type=Path)
    args = parser.parse_args()
    message = args.message if args.message is not None else args.file.read_text(encoding="utf-8")
    errors = validate(message)
    if errors:
        for error in errors:
            print(f"Invalid commit message: {error}", file=sys.stderr)
        return 1
    print("Commit message is valid.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
