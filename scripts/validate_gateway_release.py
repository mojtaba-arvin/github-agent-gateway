#!/usr/bin/env python3
"""Validate a deliberate Gateway product release and extract its notes."""

from __future__ import annotations

import argparse
from datetime import date
import re
import sys
from pathlib import Path

SEMVER = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-((?:0|[1-9][0-9]*|[0-9A-Za-z-]*[A-Za-z-][0-9A-Za-z-]*)"
    r"(?:\.(?:0|[1-9][0-9]*|[0-9A-Za-z-]*[A-Za-z-][0-9A-Za-z-]*))*))?$"
)
CHANGELOG_HEADING = re.compile(
    r"^## \[(?P<version>[^\]]+)\] - (?P<date>[0-9]{4}-[0-9]{2}-[0-9]{2})\s*$",
    re.MULTILINE,
)
ENTRY_CATEGORIES = {
    "Added",
    "Changed",
    "Fixed",
    "Security",
    "Deprecated",
    "Removed",
    "Breaking Changes",
}


class ReleaseValidationError(ValueError):
    """Raised when a candidate does not satisfy the release contract."""


def extract_release_section(changelog: str, version: str) -> str:
    matches = list(CHANGELOG_HEADING.finditer(changelog))
    for index, match in enumerate(matches):
        if match.group("version") != version:
            continue
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(changelog)
        try:
            date.fromisoformat(match.group("date"))
        except ValueError as error:
            raise ReleaseValidationError(
                f"changelog date for {version} is not a valid calendar date"
            ) from error
        section = changelog[start:end].strip()
        if not section:
            raise ReleaseValidationError(f"changelog section for {version} is empty")
        categories = re.findall(r"^### (.+?)\s*$", section, re.MULTILINE)
        if not any(category in ENTRY_CATEGORIES for category in categories):
            raise ReleaseValidationError(
                f"changelog section for {version} needs at least one recognized category"
            )
        if not re.search(r"^[-*] \S", section, re.MULTILINE):
            raise ReleaseValidationError(
                f"changelog section for {version} needs at least one user-facing bullet"
            )
        return section
    raise ReleaseValidationError(
        f"CHANGELOG.md has no dated version heading for {version}"
    )


def validate_release(version_text: str, tag: str, changelog: str) -> tuple[str, str]:
    version = version_text.strip()
    if not SEMVER.fullmatch(version):
        raise ReleaseValidationError(
            f"VERSION must be SemVer stable or prerelease; got {version!r}"
        )
    prerelease = version.partition("-")[2]
    if prerelease.startswith("dev"):
        raise ReleaseValidationError("development versions are not publishable releases")
    if tag != f"v{version}":
        raise ReleaseValidationError(
            f"tag {tag!r} must exactly match VERSION as 'v{version}'"
        )
    return version, extract_release_section(changelog, version)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True, help="exact v-prefixed Git tag")
    parser.add_argument(
        "--root", type=Path, default=Path.cwd(), help="repository root (default: cwd)"
    )
    parser.add_argument(
        "--write-notes", type=Path, help="write the validated release notes to this path"
    )
    args = parser.parse_args()

    try:
        version, section = validate_release(
            (args.root / "VERSION").read_text(encoding="utf-8"),
            args.tag,
            (args.root / "CHANGELOG.md").read_text(encoding="utf-8"),
        )
    except (OSError, ReleaseValidationError) as error:
        print(f"release validation failed: {error}", file=sys.stderr)
        return 1

    notes = (
        f"# GitHub Agent Gateway {args.tag}\n\n"
        f"See the [Gateway product release policy]"
        f"(docs/product/release-policy.md) for compatibility and upgrade guidance.\n\n"
        f"{section}\n"
    )
    if args.write_notes:
        args.write_notes.parent.mkdir(parents=True, exist_ok=True)
        args.write_notes.write_text(notes, encoding="utf-8")
    else:
        print(notes, end="")
    print(f"validated Gateway release {version}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
