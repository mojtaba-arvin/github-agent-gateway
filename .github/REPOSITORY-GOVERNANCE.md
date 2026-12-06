# Repository governance

## Default branch and pull requests

- Default branch: `main`.
- Human-authored changes enter `main` through a pull request.
- No mandatory human approvals are introduced by this policy. Existing stronger protections, if any, must be preserved.
- PR descriptions must link the real Issue associated with the topic branch.
- Squash merge is the intended integration method; the PR title is therefore validated as the final commit subject.
- Delete merged topic branches when GitHub supports the setting; never delete active or unmerged work.

## Automated acceptance

The `Repository policy` workflow emits:
- `Policy tests`: unit tests for branch and commit validators.
- `Branch name`: PR head naming and Issue linkage.
- `Commit messages`: PR title and complete paginated commit-subject validation.
- `PR gate`: aggregate job that fails if any applicable policy job fails, is cancelled, or is skipped.

The live ruleset inventory is empty, and the `main` branch metadata currently reports `protected=false`. The detailed classic branch-protection endpoint returned HTTP 403, so its full configuration is UNVERIFIED. No evidence currently shows that `PR gate` is required. The aggregate gate therefore validates PRs but does **not** yet protect merges. The active integration cannot create/update rulesets or classic protection.

## Security and Actions

- Workflow default token permission is read-only. Jobs declare narrower explicit permissions.
- Fork PR workflows receive no write permissions or secrets.
- The commit validator needs only read access to PR metadata and commit objects.
- Never expose PATs, App private keys, installation tokens, or authorization headers.
- No per-repository PAT or App private-key secret is required.

## Merge and history safety

- Do not force-push, reset, amend, rebase shared history, or rewrite merged/default-branch commits.
- Do not bypass protections or fabricate reviews.
- Preserve stronger existing controls and all legacy refs.
- Historical `Initial commit` is not rewritten.
- Post-merge default-branch CI is distinct from exact PR-head validation.

## Change control

Branch naming is canonical in [branch-naming-policy.md](../docs/branch-naming-policy.md); commit messages are canonical in [commit-message-policy.md](../docs/commit-message-policy.md). Update each policy, validator, tests, contributor instructions, and workflow in the same PR.
