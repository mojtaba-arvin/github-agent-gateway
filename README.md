# github-agent-gateway

GitHub operations gateway and agent integration project.

## Repository contribution and governance

- [Agent instructions](AGENTS.md)
- [Contributing](CONTRIBUTING.md)
- [Repository governance](.github/REPOSITORY-GOVERNANCE.md)
- [Branch naming policy](docs/branch-naming-policy.md)
- [Commit message policy](docs/commit-message-policy.md)
- [GitHub agent capabilities](.github/agent-capabilities.md)

Run policy tests with:

```bash
python3 -m unittest discover -s tests -v
```

Install the advisory local commit hook with:

```bash
python3 scripts/install_git_hooks.py
```

PR-time policy checks do not replace GitHub branch protection. The aggregate `PR gate` must be configured as a required check on `main` before merge enforcement can be claimed.
