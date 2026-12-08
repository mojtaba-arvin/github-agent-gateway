# GitHub Agent Gateway

A self-hostable, GitHub-native execution boundary that lets developers and AI agents perform approved GitHub operations across repositories through a centrally managed GitHub App.

Fork this repository to run your own Gateway. Your fork, GitHub App, actor allowlist, and target installations are independent of the upstream project.

## What it does

- Accepts versioned requests through a GitHub Issue Inbox.
- Authenticates the requester from GitHub event context and checks the fork-local trusted-actor allowlist.
- Verifies the exact target repository and the Gateway App installation.
- Mints a short-lived installation token scoped to one target repository and minimum endpoint permissions.
- Executes only registered GitHub REST operations and constrained GraphQL queries/reviewed mutations.
- Publishes a sanitized result and workflow correlation details to the request Issue.
- Keeps App private keys and installation tokens out of consumer repositories, agent prompts, Issues, artifacts, and logs.

Gateway is not a general-purpose HTTP proxy, shell runner, CI replacement, or project-policy engine. Each target repository remains responsible for its own product policy and protections.

## Start here

1. [Fork setup](docs/fork-setup.md) — create your own GitHub App, configure your fork, authorize actors, and install the App on target repositories.
2. [User guide](docs/user-guide.md) — submit requests, understand results, and verify operations.
3. [Agent guide](docs/agent-guide.md) — request-authoring and routing rules for AI agents.
4. [Capability catalog](docs/capabilities.md) — supported operations, permissions, and evidence status.
5. [Architecture](docs/architecture.md) — trust boundaries and request lifecycle.
6. [Documentation index](docs/README.md) — user, operator, agent, and maintainer references.

## Architecture at a glance

```text
Developer / AI agent
        |
        | GitHub Issue: gateway-request:v1
        v
Your Gateway fork (Issue Inbox)
        |
        +--> validate schema + trusted actor + request ID
        |
        +--> Gateway-owned GitHub Actions
                  |
                  +--> mint one-repository, minimum-permission App token
                  |
                  +--> call registered GitHub API operation
                  |
                  +--> publish gateway-result:v1
        |
        v
Your target repository
```

The operator's GitHub App is installed on each target repository. In each Gateway fork, `GATEWAY_APP_ID` is a repository Actions variable and `GATEWAY_APP_PRIVATE_KEY` is a repository Actions secret. Both are configured only in the Gateway fork; target repositories do not receive Gateway credentials.

## Important boundaries

- Use the connected GitHub integration directly when it supports the operation and the connected identity is authorized. Use Gateway when you need an operation outside that surface or the Gateway App identity and audit boundary.
- A preview comment saying `submitted_to_gateway_apply` means only that an Apply workflow was dispatched. It is not proof of execution or success.
- A workflow dispatch result is not a successful workflow conclusion. Verify the correlated target run.
- GitHub App permissions, installation selection, branch protection, rulesets, and target policy remain authoritative.
- The capability catalog distinguishes live-verified operations from code-only or partially verified features. A fork must verify its own App and installation.

## Legacy maintainer-only workflow

The separate personal Projects v2 provisioning workflow is an upstream-maintainer-specific legacy path, not part of the general forkable Issue Inbox service. See [the legacy owner quick start](docs/projects-v2.md#owner-quick-start-create-a-project-from-issues); do not copy its personal-account configuration or PAT exception into a fork.

## Development

Python 3.12+; the core and tests use the Python standard library.

```bash
python3 -m unittest discover -s tests -v
```

All contributions enter through a pull request. See [Contributing](CONTRIBUTING.md) and [Agent guidance](AGENTS.md).
