# Documentation

GitHub Agent Gateway is a self-hosted, GitHub-native execution layer for AI agents and developer tools that need approved GitHub operations beyond a direct integration's available surface, or need an independent GitHub App identity and permission boundary.

This documentation is organized around adoption: understand when Gateway adds value, fork and configure your own instance, connect target repositories, and submit verifiable requests.

## Understand the product

- [Project overview and quick start](../README.md)
- [Architecture and trust boundaries](architecture.md)
- [Capability catalog and verification status](capabilities.md)

## Adopt and operate

- [Fork and operator setup](fork-setup.md)
- [User guide](user-guide.md)

## AI agents and integrations

- [Provider-neutral agent guide](agent-guide.md)
- [ChatGPT integration notes](integrations/chatgpt/README.md)
- [Gateway Protocol v1](protocol/gateway-protocol-v1.md)
- [Issue Inbox request schema](../schemas/gateway-request-v1.schema.json)
- [Protocol request schema](../schemas/gateway-protocol-v1.schema.json)
- [Result schema](../schemas/gateway-protocol-result-v1.schema.json)

## Architecture and security

- [Gateway API execution details](gateway-api-execution.md)
- [GitHub App permission map and endpoint references](gateway/github-app-permissions.md)
- [Machine-readable capability contract](gateway/github-app-capabilities.json)

## Legacy maintainer-only workflows

- [Personal Projects v2 owner workflow](projects-v2.md) — upstream-specific legacy provisioning path; not part of the general forkable Issue Inbox capability surface.

## Maintainers

- [Contributing](../CONTRIBUTING.md)
- [Repository governance](../.github/REPOSITORY-GOVERNANCE.md)
- [Branch naming policy](branch-naming-policy.md)
- [Commit message policy](commit-message-policy.md)
- [Agent contribution rules](../AGENTS.md)

The JSON capability contract and executable registry in `gateway/api_contract.py` are authoritative for operation availability and parameter validation. This index is a navigation aid, not a second API registry.
