# github-agent-gateway

A public, GitHub-native task-validation library and workflow template for GenAI assistants with limited GitHub connectors.

**No private control repository is required or used.** There is no central inbox, scheduler, token broker, App private key, hosted service, MCP server, or external runner.

## Operating model

1. ChatGPT uses its connected GitHub integration directly for supported repository operations: Issues, comments, branches, files, commits, and pull requests. These API operations do not consume Actions runners.
2. When a task needs Git checkout, shell, build, or tests, ChatGPT creates a marked task Issue or comment in the target repository.
3. The target repository's own workflow authenticates the event actor using GitHub's immutable numeric `github.actor_id`, checks a policy file on the protected default branch, and validates the strict task envelope.
4. The workflow checks out this public gateway at a reviewed immutable commit SHA, then runs one fixed repository-owned script for the selected task type.
5. The target workflow uses only its own read-only `GITHUB_TOKEN`. It receives no central App token, PAT, or other secret.

Each target repository owns its own authorization policy, task scripts, Actions runs, and audit trail. See [target repository setup](docs/target-repository-setup.md).

## Current implementation

- Strict task-v1 parser: exact fields, bounded payload, allowlisted task types, and full immutable commit SHA.
- Per-target-repository actor/task allowlist validation.
- Target workflow template triggered by trusted Issue creation or Issue comments (never pull-request comments).
- Fixed script paths; no arbitrary shell command, workflow name, URL, or token is accepted from task text.
- Unit tests for malformed requests, spoofed/unauthorized actors, policy errors, and task-type restrictions.

## Execution boundaries

- GitHub Actions in this public repository run only this repository's own policy CI.
- GitHub Actions for actual target work run only in the target repository, if that repository has Actions enabled.
- If Actions are disabled in a target repository, direct GitHub API operations remain available through the connector, but checkout/build/test automation cannot run there.
- No cross-repository scheduler, durable global queue, priority/preemption, or exactly-once claim is made. Each task is an independently auditable GitHub event and workflow run.

## Development

Python 3.12+; standard library only.

```bash
python3 -m unittest discover -s tests -v
python3 -m gateway.cli --help
```

## Repository governance

- [Agent instructions](AGENTS.md)
- [Contributing](CONTRIBUTING.md)
- [Repository governance](.github/REPOSITORY-GOVERNANCE.md)
- [Branch naming policy](docs/branch-naming-policy.md)
- [Commit message policy](docs/commit-message-policy.md)
- [GitHub agent capabilities](.github/agent-capabilities.md)

PR-time policy checks do not replace GitHub branch protection. The aggregate `PR gate` must be configured as a required check on `main` before merge enforcement can be claimed.
