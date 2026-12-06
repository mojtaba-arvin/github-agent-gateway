# Branch naming policy

## Canonical pattern

All new human-authored task branches must match this exact full-string pattern:

```regex
^(main|(feat|fix|test|docs|refactor|perf|ci|build|chore|audit|quality)/issue-[0-9]+-[a-z0-9]+(-[a-z0-9]+)*)$
```

Allowed types are exactly: `feat`, `fix`, `test`, `docs`, `refactor`, `perf`, `ci`, `build`, `chore`, `audit`, and `quality`. The only human-authored exception is exactly `main`.

Examples:
- `feat/issue-123-add-request-routing`
- `fix/issue-124-preserve-token-scope`
- `docs/issue-125-explain-runner-setup`

Invalid examples:
- `feature/add-routing` (unsupported prefix and no Issue)
- `feat/123-add-routing` (missing `issue-`)
- `agent/issue-123-runner-work` (agent/session prefixes are prohibited)
- `Feat/issue-123-add-routing` (uppercase)
- `chore/issue-123-add__tests` (underscore)

## Issue linkage

Create or reuse a real, relevant **open** Issue in this repository before creating the branch. The numeric identifier in the branch must refer to that open Issue. PR descriptions must reference the same Issue (prefer `Closes #NUMBER`). The PR CI check verifies that the Issue exists, is not itself a pull request, and is referenced by the PR body.

## Validation

Run:

```bash
python3 scripts/check_branch_name.py feat/issue-123-add-request-routing
```

To validate the current PR head and verify its Issue reference, CI calls the validator with `--check-issue` and the pull-request body. The validator uses only Python's standard library.

## Enforcement boundary

The validator and PR workflow enforce names after a PR exists. They do not prevent arbitrary Git ref creation. A GitHub branch ruleset or push rule capable of rejecting invalid names at ref creation would need separate verified configuration; none is claimed by this document.

## Legacy transition

The initial default branch is `main`. Historical refs and open PR heads are preserved; no existing refs are mass-renamed or deleted. The policy applies prospectively to new human-authored branches and PRs. GitHub-generated bot refs may be inventoried separately, but are never accepted by the human validator.

## Ownership and changes

This document is the canonical source of truth. Update the validator, tests, CI and this document together in one PR. Do not introduce parallel prefix lists or undocumented exceptions.
