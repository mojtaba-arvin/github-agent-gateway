# github-agent-gateway

A GitHub-native control plane for GenAI assistants with limited GitHub connectors.

The repository provides the reusable implementation layer. The privileged command inbox, policy values, GitHub App credentials, ingress, scheduler, and audit records belong in the private `mojtaba-arvin/commands` control repository. This public repository must never be used as a privileged command inbox.

## Current implementation

- Strict version-1 command envelope and JSON Schema.
- Numeric actor identity checks and default-deny repository/operation allowlists.
- Operation-specific payload validation.
- Priority selection P0-P3 with aging, state-transition rules, lease-expiry detection, and idempotency markers.
- Allowlisted GitHub REST executor; no arbitrary URL, GraphQL, shell, or workflow-name input.
- Reusable GitHub Actions workflow for private control-plane callers.
- Least-privilege target task workflow template that does not receive central credentials.
- Architecture and private control-repository integration contract.

## Important deployment boundary

This repository is an implementation package, not yet a complete end-to-end installation. The private inbox Issue adapter, ingress workflow, durable scheduler orchestration, GitHub App token minting, audit persistence, and recovery workflow must be installed in the private `commands` repository before describing the system as operational. See [private control repository setup](docs/private-control-repository-setup.md).

## Development

Python 3.12+; standard library only.

```bash
python3 -m unittest discover -s tests -v
python3 -m gateway.cli --help
```

See [architecture](docs/architecture.md) and [command contract](docs/command-contract.md).

## Repository governance

- [Agent instructions](AGENTS.md)
- [Contributing](CONTRIBUTING.md)
- [Repository governance](.github/REPOSITORY-GOVERNANCE.md)
- [Branch naming policy](docs/branch-naming-policy.md)
- [Commit message policy](docs/commit-message-policy.md)
- [GitHub agent capabilities](.github/agent-capabilities.md)

PR-time policy checks do not replace GitHub branch protection. The aggregate `PR gate` must be configured as a required check on `main` before merge enforcement can be claimed.
