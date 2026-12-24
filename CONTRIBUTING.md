# Contributing

1. Find or create a relevant open Issue. Human-authored Issue titles must follow [Issue title policy](docs/contributing/issue-title-policy.md); validate locally with `python3 scripts/check_issue_title.py --title 'feat(protocol): add request validation'`.
2. Use `<type>/issue-<number>-<lowercase-kebab-slug>`. Allowed types and the exact regex are defined in [Branch naming policy](docs/contributing/branch-naming-policy.md).
3. Validate locally: `python3 scripts/check_branch_name.py <branch>`.
4. Use Conventional Commit headers as defined in [Commit message policy](docs/contributing/commit-message-policy.md). Validate with `python3 scripts/check_commit_message.py --message 'type(scope): summary'`.
5. Install the local commit hook with `python3 scripts/install_git_hooks.py`.
6. Open a PR against `main`, include `Closes #NUMBER`, and wait for the exact-head `PR gate` to pass.
7. If CI or review finds a repairable problem, push the correction to the same head branch and keep the existing PR. Do not close it and create a replacement. Reopen a closed, unmerged PR when its branch is still available. A genuinely necessary replacement must include `Supersedes: #PR_NUMBER` and `Supersession reason: ...`; the required PR continuity check validates this against the linked Issue timeline.

For an exceptional replacement, include both fields in the PR body (and only after the predecessor can no longer be continued):

```text
Supersedes: #123
Supersession reason: the predecessor branch is unavailable and its work cannot be safely resumed
```

Gateway transport Issues are machine-generated exceptions: `[Gateway Request]` and `[Gateway Protocol]` titles retain their documented formats and are validated separately. Do not apply the human-authored title grammar to their request envelopes.

The local hook is advisory and can be bypassed. The PR workflow validates after a PR exists; it does not prevent arbitrary ref creation. GitHub-side merge protection is only effective after the aggregate `PR gate` is configured as required in the target branch ruleset/protection.
