# Bootstrap branch-name enforcement during initialization

Gateway treats branch-name enforcement as part of Bootstrap initialization, not as a best-effort follow-up.

## Required order

1. Validate the initiating human's exact GitHub user ID and login against the target repository's collaborator-permission response. Require effective `admin` before any initialization write.
2. Create or reuse the initialization PR through the normal Bootstrap adoption flow.
3. Re-read the PR and require that it is still open and unmerged, targets the exact repository's default branch, uses a same-repository head, and has the exact head SHA returned by Apply.
4. Require the canonical branch name and a complete check-run inventory. The `PR gate` check run must be completed successfully for that exact SHA and originate from the trusted GitHub Actions application.
5. Detect whether GitHub supports the `branch_name_pattern` Ruleset rule for the target owner. Verify the selected enforcement mode before the Gateway request is considered successful.
6. After the initialization PR is merged, run the post-merge administration audit. The repository is not operational until that audit confirms the applicable enforcement mode.

## Enforcement modes

The policy is pinned to Bootstrap v1.0.14 release commit `20bbb2863a341c8cf78095afef59fff6f3b9f6b7` (functional source `99ea6c215c817d4fe8bd4d0667cc02095e9576fb` and Gateway child v0.4.0 at `1adf15e1a814099b07c9430b4a83ce0162de8e26`), file `scripts/github-repository-bootstrap/bootstrap.sh`; the previous Bootstrap v1.0.13 release commit `876d8c1164c120be2a3c0fba8c6c67045ab32bc2` remains compatibility-only for already-bound work.

### Enterprise Organization

**Pre-create enforcement**

When the target is an Enterprise Organization that supports branch-name metadata Rulesets, Gateway mints a separate, short-lived, target-scoped App token only after the exact-head PR gate succeeds. That token explicitly requests only Repository Administration: write; GitHub automatically includes Metadata: read. The preflight token retains the Checks and Pull requests read permissions needed to verify the exact-head PR gate; those permissions are not added to the Ruleset token.

Gateway creates or idempotently verifies `canonical-branch-naming` with:

- Target: branches
- Enforcement: active
- Ref scope: all branches (`~ALL`), no exclusions
- Rule: exact pinned Bootstrap `branch_name_pattern` regular expression
- Bypass actors: none

Gateway then GETs the complete Ruleset and verifies its ID, scope, pattern, enforcement, and bypass actors. A conflict is fail-closed; unrelated Rulesets are preserved.

### Personal account or non-Enterprise Organization

**Post-create cleanup**

GitHub does not expose the `branch_name_pattern` Ruleset capability for personal-account repositories, and Bootstrap deliberately uses a create-event cleanup guard for personal and non-Enterprise targets. Gateway must not misclassify this platform limitation as a missing App permission or repeatedly attempt an unsupported Ruleset.

Instead, after the exact-head PR gate succeeds, Gateway verifies that the PR head contains both files byte-for-byte equal to the pinned Bootstrap source:

- `.github/workflows/branch-name-enforcement.yml`
- `scripts/enforce_branch_name.py`

The result is `POST_CREATE_CLEANUP_VERIFIED`, with `pre_create_blocking=false`. This is explicit post-create cleanup, not a pre-receive rejection. The post-merge audit re-reads both files at the exact merge SHA and requires their Git blob SHAs to match the pinned Bootstrap v1.0.14 source; structurally similar but byte-different files are not verified. Invalid refs are removed by the create-event workflow; historical refs are not renamed or deleted by initialization.

The `mojtaba-arvin/github-repository-bootstrap` repository is owned by a personal account, so its applicable mode is this post-create cleanup fallback. The fallback workflow and validator are present in the pinned v1.0.14 source.

## Failure and retry behavior

- Missing or non-admin actor, wrong repository/PR/head, noncanonical head branch, untrusted or unsuccessful PR gate: block before Ruleset mutation.
- Missing fallback files or byte mismatch: report enforcement not verified; do not claim initialization success.
- Existing conflicting Ruleset: fail closed; never overwrite it.
- POST accepted but readback unavailable or mismatched: report an unknown/partial result and require reconciliation; never report success.
- No target workflow receives the Gateway App private key or the Ruleset token.
- Initialization never renames or deletes historical refs.

## Result contract

The Gateway result includes `branch_enforcement_mode`, `branch_enforcement_verified`, `pre_create_blocking`, and the detailed Ruleset or fallback-file readback evidence. `installation_operational` remains false until the initialization PR is merged and the post-merge administration audit passes.
