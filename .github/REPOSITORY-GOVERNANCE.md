# Repository governance

## Default branch and pull requests

- Default branch: `main`.
- Human-authored changes enter `main` through a pull request.
- No mandatory approving-review count is configured by the main ruleset; review-thread resolution and the unattributed-change safeguard still apply.
- PR descriptions must link the real Issue associated with the topic branch.
- Squash merge is the intended integration method; the PR title is therefore validated as the final commit subject.
- Delete merged topic branches when GitHub supports the setting; never delete active or unmerged work.

## Live GitHub rulesets

The live Rulesets API inventory contains three active repository rulesets:

| Ruleset | ID | Scope |
| --- | ---: | --- |
| Agent-friendly default branch protection | `28862906` | `refs/heads/main` |
| Protect Gateway atomic claim tags | `29367433` | `refs/tags/gateway-claims-*` |
| Protect product release tag immutability | `29347833` | `refs/tags/v*` |

The main ruleset is active, has no bypass actors, and:

- Requires changes to reach `main` through a pull request.
- Requires the strict `PR gate` status check from GitHub Actions integration `15368`.
- Blocks branch deletion and non-fast-forward updates.
- Requires review-thread resolution.
- Requires extra approval for unattributed changes.
- Sets required approving reviews to `0`; this does not remove the separate review-thread-resolution or unattributed-change safeguards.
- Allows the repository's enabled merge methods: merge-commit, squash, and rebase.

The `PR gate` is therefore required for merges to `main`. Its workflow runs the repository unit-test suite and policy checks, including branch-name, commit-message, workflow-template, and catalog validation.

The two tag rulesets block updates and deletion for their respective tag patterns. They have no bypass actors.

Repository metadata reports `main.protected=false`. This is the classic branch-protection metadata flag; it does not describe repository rulesets and is not evidence that `main` is unprotected. The connected integration's read of the classic branch-protection endpoint returned HTTP 403 (resource not accessible by integration). That response leaves classic branch-protection configuration unverified; it does not prove that a classic protection resource is absent or present.

## Security and Actions

- Workflow default token permission is read-only. Jobs declare narrower explicit permissions.
- Fork PR workflows receive no write permissions or secrets.
- The commit validator needs only read access to PR metadata and commit objects.
- Never expose PATs, App private keys, installation tokens, or authorization headers.
- Target repositories do not need a PAT or copied App private key. The Gateway App private key remains confined to this Gateway deployment's protected Actions secrets.

## Merge and history safety

- Do not force-push, reset, amend, rebase shared history, or rewrite merged/default-branch commits.
- Do not bypass protections or fabricate reviews.
- Preserve stronger existing controls and all legacy refs.
- Historical `Initial commit` is not rewritten.
- Post-merge default-branch CI is distinct from exact PR-head validation.

## Change control

Branch naming is canonical in [branch-naming-policy.md](../docs/contributing/branch-naming-policy.md); commit messages are canonical in [commit-message-policy.md](../docs/contributing/commit-message-policy.md). Update each policy, validator, tests, contributor instructions, and workflow in the same PR.
