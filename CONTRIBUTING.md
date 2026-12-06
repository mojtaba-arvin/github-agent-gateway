# Contributing

1. Find or create a relevant open Issue before creating a human-authored branch.
2. Use `<type>/issue-<number>-<lowercase-kebab-slug>`. Allowed types and the exact regex are defined in [Branch naming policy](docs/branch-naming-policy.md).
3. Validate locally: `python3 scripts/check_branch_name.py <branch>`.
4. Use Conventional Commit headers as defined in [Commit message policy](docs/commit-message-policy.md). Validate with `python3 scripts/check_commit_message.py --message 'type(scope): summary'`.
5. Install the local commit hook with `python3 scripts/install_git_hooks.py`.
6. Open a PR against `main`, include `Closes #NUMBER`, and wait for the exact-head `PR gate` to pass.

The local hook is advisory and can be bypassed. The PR workflow validates after a PR exists; it does not prevent arbitrary ref creation. GitHub-side merge protection is only effective after the aggregate `PR gate` is configured as required in the target branch ruleset/protection.
