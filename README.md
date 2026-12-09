# GitHub Agent Gateway

## Agent skill and target installation

The canonical agent-invoked lifecycle skill is [`skills/github-agent-gateway/SKILL.md`](skills/github-agent-gateway/SKILL.md). It owns installation, upgrade, audit, repair, privileged API routing, and acceptance workflows for explicitly named target repositories.

The complete read-only task-v1 installation bundle is maintained under [`templates/`](templates/README.md) and verified by `tests/test_agent_skill_contract.py`. Consumers do not copy the Skill: `.github/agent-gateway-skill.json` pins the canonical Skill path and version to the same immutable Gateway commit recorded by `.github/agent-gateway.json` `gateway_ref`. Consumers explicitly upgrade through the Skill `UPGRADE` mode and a normal target PR; `AUDIT` is read-only. No target-side updater workflow or Gateway credential is installed.

**Extend what AI agents can do with GitHub—through a self-hosted, GitHub-native execution boundary.**

GitHub Agent Gateway gives developers and AI agents a reusable way to perform approved GitHub operations that may be missing from a direct GitHub integration, or that need a separate GitHub App identity and permission boundary.

It is designed for independent developers, open-source maintainers, and builders of AI developer tools who want more than a read-only or limited integration—without building and maintaining a separate GitHub API integration for every operation.

## The problem

AI agents are increasingly used to work with GitHub repositories. A direct GitHub integration is the simplest option when it already supports the requested operation. But an agent's workflow can outgrow that integration: it may need to manage labels, tags, releases, workflow runs, deployments, repository metadata, review comments, or other operations that are not exposed by the connected integration.

Building a custom integration for every missing operation adds implementation, credential, permission, and maintenance work. Giving an agent a broad API surface is not a good substitute.

**The gap: the GitHub operations an agent needs are not always the operations its direct GitHub integration exposes.**

## Who it is for

**AI-powered Repository Operators & Tool Builders** use AI assistants, agents, or AI-enabled products to perform operations on GitHub repositories.

- **Repository operators** use AI to maintain and operate repositories they own or maintain.
- **Tool builders** build AI assistants, agents, or products that need a reusable, controlled execution layer for GitHub operations.

This is not limited to private repositories, large teams, or enterprise environments. If a direct GitHub integration already supports the operation and its connected identity is sufficient, use that integration instead—Gateway is an extension, not a mandatory intermediary.

## Ownership principles

Gateway is **Personal-first, Organization-optional, and ownership-independent**:

1. **Personal-first:** a Personal GitHub account and Personal-owned target repositories are sufficient for all essential repository-scoped capabilities. No Organization is required.
2. **Organization-optional:** Organization-specific behavior is enabled only for matching Organization-owned resources. GH-018 is the optional Organization Projects v2 capability and requires the target repository and Project to belong to the same Organization.
3. **No ownership coupling:** the Gateway repository owner does not determine the target repository owner. Moving the Gateway repository into an Organization must not require moving Personal-owned targets or changing their ownership/configuration.

The GitHub App installation on each exact target repository is the authorization boundary. See [Architecture and trust boundaries](docs/product/architecture.md#ownership-principles) for the ownership matrix and transfer compatibility contract.

## How it works

Gateway provides a central, GitHub-native execution path. The operator forks this repository, configures their own GitHub App, authorizes trusted request actors, and installs the App on selected target repositories.

```mermaid
flowchart TB
    USERS["AI-powered Repository Operators & Tool Builders"]
    CLIENT["AI Assistant / Agent / Developer Tool"]
    DIRECT["Direct GitHub Integration"]
    TARGET["Target GitHub Repositories"]
    INBOX["Your Gateway Fork<br/>Issue Inbox"]
    ACTIONS["Gateway-owned GitHub Actions<br/>Preview · Apply"]
    APP["Operator-owned GitHub App<br/>Short-lived, repository-scoped token"]
    RESULT["Sanitized result<br/>Request Issue · Workflow correlation"]

    USERS --> CLIENT
    CLIENT -->|"Use when the integration supports the operation"| DIRECT
    DIRECT --> TARGET
    CLIENT -->|"Submit a versioned request when extra capability or App identity is needed"| INBOX
    INBOX -->|"Issue event"| ACTIONS
    ACTIONS -->|"Validate actor, target, operation and policy"| APP
    APP -->|"Execute registered GitHub API operation"| TARGET
    TARGET -->|"Execution outcome"| ACTIONS
    ACTIONS -->|"Verify/read back where supported; publish result"| RESULT
    RESULT -->|"Read through authenticated Issue access"| CLIENT
```

The GitHub App belongs to the Gateway operator. Its installation determines which repositories and permissions are available. The operation registry determines which API operations and parameter shapes Gateway accepts. Target repository protections and policy remain authoritative.

## What makes it different

| Capability | Why it matters |
|---|---|
| **GitHub-native and self-hosted** | Run your own Gateway fork using GitHub Actions rather than depending on a separate hosted execution service. |
| **Independent GitHub App identity** | Execute through an App owned by the operator, separate from the requester's connected GitHub identity. |
| **Repository-scoped, minimum-permission tokens** | Mint short-lived installation tokens for one target repository and the permissions required by the selected operation. |
| **Registered capability catalog** | Expose explicit REST operations and constrained GraphQL requests instead of an unrestricted API or shell proxy. |
| **Reusable execution layer** | Let different agents or clients use the same operator-managed capabilities and authorization boundary. |
| **Auditable request lifecycle** | Keep the request, preview, result, and workflow correlation together in GitHub. |
| **Fail-closed execution** | Validate the actor, target, operation, payload, installation, and replay state before executing. |

Gateway is not a general-purpose HTTP proxy, shell runner, CI replacement, or project-policy engine. It does not bypass branch protection, rulesets, repository permissions, or target-owned controls.

## When to use Gateway

- Use the connected GitHub integration directly when it supports the operation and the connected identity is authorized.
- Use Gateway when the direct integration does not expose the needed operation, or when the operation should run under the Gateway operator's GitHub App identity and permission boundary.
- Consider a custom MCP server or integration when you need a direct tool interface, custom transport, or capabilities that Gateway does not provide. Gateway is not itself a native ChatGPT MCP connection.

## Current interaction model

The current Gateway interface is a **GitHub Issue Inbox backed by GitHub Actions**:

1. An authorized requester creates an Issue in their own Gateway fork using the `gateway-request:v1` envelope.
2. Gateway validates the request and dispatches its Apply workflow.
3. The Apply workflow mints a short-lived App installation token scoped to the exact target repository and minimum required permissions.
4. Gateway executes the registered operation and publishes a sanitized result to the request Issue.

An agent or client must have an authenticated way to create and read GitHub Issues in the operator's Gateway fork, or use the documented CLI adapter. The repository does not automatically add a Gateway tool to ChatGPT, create an MCP connection, or grant a client access merely because it has read this documentation.

A preview marked `submitted_to_gateway_apply` means only that the Apply workflow was dispatched. It is not proof that the target operation succeeded. Verify the correlated result and, for workflow dispatches, the target run's terminal conclusion.

## Start here

Choose the path that matches your role—there is no need to read every document:

- **Evaluate Gateway:** start with this README, then [capabilities](docs/product/capabilities.md) and [ChatGPT integration notes](docs/integrations/chatgpt/README.md).
- **Install or upgrade your own Gateway:** use the single [Fork and operator setup](docs/operator/fork-setup.md) guide. It is the canonical sequence for App setup, installation, first-request verification, and upgrades.
- **Submit a request:** use the [User guide](docs/operator/user-guide.md).
- **Integrate an AI agent/client:** use the [Agent guide](docs/agent/agent-guide.md), then [Protocol v1](docs/agent/protocol/gateway-protocol-v1.md).
- **Review or extend the implementation:** use [Architecture](docs/product/architecture.md), [API execution reference](docs/product/gateway-api-execution.md), and [Capability contracts](docs/reference/gateway/README.md).
- **Contribute to this repository:** start with [AGENTS.md](AGENTS.md) and [CONTRIBUTING.md](CONTRIBUTING.md).

[Complete documentation map](docs/README.md) identifies the current product, operator, agent, and reference documentation.

## Security model

- The Gateway fork stores `GATEWAY_APP_ID` as an Actions variable and `GATEWAY_APP_PRIVATE_KEY` as an Actions secret.
- Target repositories do not receive Gateway credentials.
- The requester is authenticated from GitHub event context and checked against the fork-local trusted actor allowlist.
- The App installation limits accessible repositories and permissions.
- The operation registry limits which API calls and payloads can be executed.
- Target repository protections and policy remain in force.
- Installation tokens are short-lived and scoped to one target repository and minimum permissions.

See [Architecture and trust boundaries](docs/product/architecture.md) and [Fork and operator setup](docs/operator/fork-setup.md) before enabling write capabilities.

## Maintainer-only Personal Projects workflow

The separate personal-account Projects v2 provisioner is a maintainer-only exception, not GH-018 and not part of the general forkable Issue Inbox capability. GH-018 is organization-owned Projects v2 and requires an Organization Projects App grant. See [the maintainer-only personal Projects guide](docs/maintainers/projects-v2.md#owner-quick-start-create-a-project-from-issues) only when operating that separate upstream workflow; never copy its PAT exception into a fork.

For the distinction between organization-owned GH-018 and the maintainer-only personal provisioner, see the [Projects v2 guide](docs/maintainers/projects-v2.md).

## Capability status

The catalog distinguishes live-verified operations from bounded or code-only capabilities. Live evidence from the upstream maintainer's environment does not automatically verify a new fork's App, installation, actor policy, or Actions configuration. Every operator must complete the [first safe request](docs/operator/fork-setup.md#6-run-a-first-safe-request).

## Development

Python 3.12+; the core and tests use the Python standard library.

```bash
python3 -m unittest discover -s tests -v
```

All contributions enter through a pull request. See [Contributing](CONTRIBUTING.md) and [Agent guidance](AGENTS.md).
