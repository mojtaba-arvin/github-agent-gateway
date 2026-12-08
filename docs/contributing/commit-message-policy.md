# Commit message policy

## Header

Use a Conventional Commit header:

```text
<type>(<optional-scope>)<optional-breaking-marker>: <lowercase summary>
```

The deterministic header grammar is:

```regex
^(feat|fix|docs|test|refactor|perf|build|ci|chore|revert)(\([a-z0-9]+(-[a-z0-9]+)*\))?(!)?: [a-z0-9][a-z0-9 ,:'"/()+=_-]*$
```

- Allowed types: `feat`, `fix`, `docs`, `test`, `refactor`, `perf`, `build`, `ci`, `chore`, `revert`.
- Scope is optional; when present it is lowercase kebab-case.
- Summary is lowercase, specific, action-oriented, and has no trailing period. Canonical capitalization is permitted only for the approved product name `GitHub` and the acronym `API`; the validator normalizes those exact tokens for grammar checks.
- Header maximum: 100 characters.
- Avoid vague subjects such as `updates`, `work`, `misc`, `fix stuff`, and `WIP`.
- Use `!` for a breaking change and include a non-empty `BREAKING CHANGE:` footer explaining the incompatibility and migration impact.
- A generated Git merge commit beginning with `Merge ` is accepted only when the GitHub API confirms that the commit has two or more parents. A user-authored single-parent message cannot claim this exception. No blanket bot exception is configured.

Examples:
- `feat(router): add scoped operation dispatch`
- `fix(auth): reject expired installation tokens`
- `test(api): cover permission denial responses`
- `docs(security): clarify token isolation`
- `feat(api)!: remove the legacy endpoint` followed by a non-empty `BREAKING CHANGE:` footer.

## Enforcement layers

- `scripts/check_commit_message.py` is the deterministic source of truth.
- `scripts/install_git_hooks.py` installs an advisory native `commit-msg` hook for the current clone.
- `scripts/check_pr_commits.py` validates the PR title and every commit subject using complete paginated GitHub API enumeration; it fails closed on API or pagination errors.
- `.github/workflows/policy.yml` runs policy tests and the PR checks, then emits the aggregate `PR gate`.

The validator checks syntax, allowed types, scope, length, punctuation, generic subjects, and breaking-change footer structure. Whether a sentence is genuinely imperative or meaningful remains editorial guidance and is not falsely represented as machine-verifiable.

## Merge behavior and enforcement boundary

The repository currently allows squash, merge-commit, and rebase merges. Its squash title setting is `COMMIT_OR_PR_TITLE`, and its squash message setting is `COMMIT_MESSAGES`; this policy chooses squash as the intended method and validates the PR title plus every PR commit subject. This is a documented convention, not a restriction on the other enabled merge methods. The live ruleset inventory is empty and `main` reports `protected=false`; the detailed classic branch-protection endpoint returns HTTP 403, so full classic details remain UNVERIFIED. No evidence shows that `PR gate` is required. PR CI validates changes but does not yet prevent an unvalidated merge.

The initial commit subject `Initial commit` is historical default-branch history and is not rewritten. Future changes are governed prospectively.
