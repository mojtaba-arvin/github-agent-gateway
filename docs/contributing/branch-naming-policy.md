# Branch naming policy

## Canonical pattern

All new human-authored task branches must match this exact full-string pattern:

```regex
^(main|(feat|fix|test|docs|refactor|perf|ci|build|chore|audit|quality)/issue-[1-9][0-9]*(?:-recovery-[1-9][0-9]*)?)$
```

Allowed types are exactly: `feat`, `fix`, `test`, `docs`, `refactor`, `perf`, `ci`, `build`, `chore`, `audit`, and `quality`. The only human-authored exception is exactly `main`. Slugs are deliberately prohibited so the same Issue cannot produce many competing branch names. A recovery branch may use only the explicit `-recovery-N` suffix.

Examples:
- `feat/issue-123`
- `fix/issue-124-recovery-1`
- `docs/issue-125`

Invalid examples:
- `feature/issue-123` (unsupported prefix)
- `feat/123` (missing `issue-`)
- `docs/issue-125-explain-runner-setup` (slug is prohibited)
- `feat/issue-0` and `feat/issue-01` (zero and leading zero are prohibited)
- `agent/issue-123` (agent/session prefixes are prohibited)
- `feat/issue-123-recovery-0` (recovery number must be positive)

## Issue linkage

Create or reuse a real, relevant **open** Issue in this repository before creating the branch. The numeric identifier in the branch must refer to that open Issue. PR descriptions must reference the same Issue (prefer `Closes #NUMBER`). The PR CI check verifies that the Issue exists, is not itself a pull request, and is referenced by the PR body.

## Validation

Run:

```bash
python3 scripts/check_branch_name.py feat/issue-123
```

To validate the current PR head and verify its Issue reference, CI calls the validator with `--check-issue` and the pull-request body. The validator uses only Python's standard library.

## Enforcement boundary

The validator and PR workflow enforce names after a PR exists. They do not prevent arbitrary Git ref creation. A GitHub branch ruleset or push rule capable of rejecting invalid names at ref creation would need separate verified configuration; none is claimed by this document.

## Legacy transition

The initial default branch is `main`. Historical refs and open PR heads are preserved; no existing refs are mass-renamed or deleted. The policy applies prospectively to new human-authored branches and PRs. GitHub-generated bot refs may be inventoried separately, but are never accepted by the human validator.

## Ownership and changes

This document is the canonical source of truth. Update the validator, tests, CI and this document together in one PR. Do not introduce parallel prefix lists or undocumented exceptions.
