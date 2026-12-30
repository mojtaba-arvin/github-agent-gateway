# ADR-0011: Target-scoped, source-pinned branch policy compatibility

- Status: Accepted
- Date: 2026-12-30
- Related issue: #19336

## Context

The Gateway generic REST capability creates Git refs through `POST /git/refs`. Its canonical global branch-name policy intentionally rejects consumer-specific names such as `work/issue-N-execution` and `docs/issue-N-acceptance`. Widening that global expression would silently expand branch creation across every repository.

The `ai-service-marketplace` consumer has a separate, syntax-only validator at `scripts/validate_branch_name.py`. Its exact Git blob is pinned as `1c491eef3a34d8d7d9fc764909cfd3bbf7531bac`.

## Decision

Use an explicit target-scoped adapter for `mojtaba-arvin/ai-service-marketplace` only.

Every new branch-creation request for this repository must include `expected_policy_blob_sha` equal to the pinned validator blob. The Gateway supports these exact new-ref rules:

- `work/issue-N-execution`
- `work/issue-N-recovery-K`
- `docs/issue-N-acceptance`
- `chore/issue-N-bootstrap-update-<12 lowercase hex>`
- `chore/issue-N-template-update-<12 lowercase hex>`
- `feat/issue-N-bootstrap-adoption-<12 lowercase hex>`

The target validator's `main`, reserved governance ref, and legacy-open-ref exceptions are intentionally not treated as permission to create those refs.

## Verification and evidence

1. Contract validation requires the exact source blob pin and exactly one supported rule match.
2. Preview reads the target repository's current default branch and validator file, verifies the returned Git blob SHA and recomputes the Git blob hash from the decoded bytes. Missing, changed, unreadable, or malformed source fails closed.
3. Preview persists the source path, source ref, blob SHA, policy version, branch name, exact matched rule ID, and matched pattern in the Gateway queue record.
4. Apply repeats the live source verification with the target installation token immediately before creating the ref.
5. Terminal result evidence includes the same verified source and exact rule match.

The target-specific adapter does not alter the Gateway's global branch regex. Other repositories reject `expected_policy_blob_sha` and continue using the canonical Gateway naming policy.

## Security boundary

This adapter mirrors the consumer validator's syntax only. It does not authorize protected paths, prove issue linkage, bypass branch protection, waive required checks, or replace the consumer's Work Item Guard. Existing target branch protections and CI remain authoritative.

If the consumer validator changes, branch creation fails closed until the source pin, explicit rules, fixture, and tests are reviewed and updated together.
