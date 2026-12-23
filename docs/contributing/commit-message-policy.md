# Commit message and PR-title policy

This repository uses a conventional-commit style for commit subjects and pull request titles. The policy is intentionally small: it improves history scanning and makes release notes easier to prepare without imposing a large taxonomy.

## Accepted subject format

`<type>(<scope>): <summary>`

- Use a lowercase type and scope.
- Keep the summary imperative and concise.
- Do not end the summary with a period.
- Prefer a scope that names the affected subsystem or product area.

Common types include `feat`, `fix`, `docs`, `test`, `refactor`, `build`, `ci`, and `chore`.

Examples:

- `feat(gateway): add bounded queue admission`
- `fix(api): reject stale branch deletion requests`
- `docs(operations): clarify recovery procedure`

## Pull request titles

Pull request titles use the same format as commit subjects. The PR gate validates both the title and commit subjects so that squash merges retain a useful, policy-compliant subject.

## Merge behavior and enforcement

The repository enables merge-commit, squash, and rebase merges. Squash is the preferred method for ordinary feature work because it keeps the main-branch history compact, but the repository does not prohibit the other enabled methods.

The live GitHub Rulesets API inventory contains three active rulesets:

| Ruleset | ID | Target |
| --- | ---: | --- |
| Agent-friendly default branch protection | `28862906` | `refs/heads/main` |
| Protect Gateway atomic claim tags | `29367433` | Gateway atomic-claim tags |
| Protect product release tag immutability | `29347833` | Product release tag immutability |

The main-branch ruleset is active and has no bypass actors. It:

- Requires changes to reach `main` through a pull request.
- Requires the strict `PR gate` status check from GitHub Actions integration `15368`, so the PR branch must be up to date.
- Blocks branch deletion and non-fast-forward updates.
- Requires review-thread resolution.
- Requires extra approval for unattributed changes.
- Sets required approving reviews to `0`; this does not remove the separate review-thread-resolution or unattributed-change safeguards.
- Preserves the repository's enabled merge methods: merge-commit, squash, and rebase.

The `PR gate` is therefore required for merges to `main`. Its workflow runs the repository unit-test suite and policy checks, including branch-name, commit-message, workflow-template, and catalog validation.

Repository metadata currently reports `main.protected=false`. That field describes classic branch protection; it is not evidence that `main` is unprotected by rulesets. The connected integration's read of the classic branch-protection endpoint returned HTTP 403 (resource not accessible by integration). This leaves classic branch-protection configuration unverified; it does not prove that a classic protection resource is absent or present. The Rulesets API independently confirms the active branch and tag rulesets above.
