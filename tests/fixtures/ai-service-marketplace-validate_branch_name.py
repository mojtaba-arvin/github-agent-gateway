#!/usr/bin/env python3
"""Consumer-specific branch-name validator for ai-service-marketplace.

This is a syntax-only policy hook. It does not authorize protected paths,
validate issue linkage, or mutate refs.
"""
from __future__ import annotations

import re
import sys

ISSUE_EXECUTION = re.compile(r"^work/issue-[1-9][0-9]*-execution$")
ISSUE_RECOVERY = re.compile(r"^work/issue-[1-9][0-9]*-recovery-[1-9][0-9]*$")
DOCUMENTATION_ACCEPTANCE = re.compile(r"^docs/issue-[1-9][0-9]*-acceptance$")
GENERATED_BOOTSTRAP_UPDATE = re.compile(
    r"^chore/issue-[1-9][0-9]*-(?:bootstrap-update|template-update)-[0-9a-f]{12}$"
)
GENERATED_BOOTSTRAP_ADOPTION = re.compile(
    r"^feat/issue-[1-9][0-9]*-bootstrap-adoption-[0-9a-f]{12}$"
)
RESERVED_GOVERNANCE_REFS = {
    "ci/issue-581-maintainer-authorized-workflow-change-path",
}

LEGACY_OPEN_REFS = {
    "chore/issue-962-template-update-0-2-23",
    "docs/issue-1019-accept-price-004",
}


def is_valid_branch_name(name: str) -> bool:
    """Return whether name conforms to this consumer's branch policy."""
    if not isinstance(name, str):
        return False
    if name == "main":
        return True
    if name in RESERVED_GOVERNANCE_REFS or name in LEGACY_OPEN_REFS:
        return True
    return any(
        pattern.fullmatch(name)
        for pattern in (
            ISSUE_EXECUTION,
            ISSUE_RECOVERY,
            DOCUMENTATION_ACCEPTANCE,
            GENERATED_BOOTSTRAP_UPDATE,
            GENERATED_BOOTSTRAP_ADOPTION,
        )
    )

def main() -> int:
    """Validate one branch name for local preflight."""
    if len(sys.argv) != 2:
        print("Usage: python3 scripts/validate_branch_name.py <branch-name>", file=sys.stderr)
        return 2
    name = sys.argv[1]
    if is_valid_branch_name(name):
        print(f"Accepted branch name: {name}")
        return 0
    print(
        f"Rejected branch name: {name!r}. Ordinary work must use "
        "work/issue-N-execution; documented recovery uses work/issue-N-recovery-K. "
        "See docs/governance/branch-naming.md.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
