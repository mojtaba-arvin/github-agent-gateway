# Trusted Bootstrap Repair v1

The trusted-bootstrap-repair:v1 contract represents a narrowly scoped proposal for repairing a known failure in trusted repository policy code.

## Security boundary

- The validator in gateway/trusted_bootstrap_repair.py is independent of the target repository and accepts only a code-owned repair profile.
- The request binds the target repository, default branch, exact base and PR head SHAs, authenticated actor, source Issue, current file digest, and proposed file digest. The App installation ID is injected by Gateway from its authenticated target-installation context and is included in the canonical request digest; callers cannot choose it.
- The only initial profile is compare-api-head-sha-v1, restricted to scripts/check_commit_identity.py in resilient-delivery.
- Unknown fields, duplicate JSON keys, arbitrary paths, arbitrary commands, stale refs, actor or installation mismatches, and content digest mismatches fail closed.
- The validator returns a canonical request digest. It does not execute proposed code or perform GitHub writes.

## Execution requirements

A trusted executor must obtain actor and installation identity from authenticated GitHub event context, then independently read the target repository, default branch, base SHA, PR head SHA, and both file contents. It must call the validator before preparing a PR and re-read refs and file digests immediately before any write.

The executor must never run code from the PR head. It must not alter required checks, branch protection, rulesets, or bypass actors. PR preparation and protected-main migration are separate operations.

## Existing protected repositories

A PR-only workflow cannot repair a required check that runs trusted code from the protected base branch: the failing check continues to load the old validator until that validator is on the base branch. If no pre-existing trusted repair path exists, a migration needs a separately authorized, one-time administrative change or another independently trusted control-plane route. This contract does not silently grant that authority and does not claim that a normal PR can break the deadlock.

## Validation

Run: python -m unittest tests.test_trusted_bootstrap_repair

The contract schema is schemas/trusted-bootstrap-repair-v1.schema.json.
