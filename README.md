# GitHub Agent Gateway

**Extend what AI agents can do with GitHub—without giving them unrestricted access.**

<p align="center">
  <img src="assets/github-agent-gateway-landscape.gif" alt="GitHub Agent Gateway workflow demonstration" width="100%" />
</p>

GitHub Agent Gateway is a self-hosted, GitHub-native execution layer for AI-powered repository operators and tool builders. It fills the gaps left by direct GitHub integrations and provides a separate GitHub App identity, tightly scoped permissions, and an auditable request lifecycle.

Imagine your AI assistant is connected to a project through the official GitHub Connector. It handles everyday repository work. Then you ask it to publish a Release or clean up labels—but the Connector does not expose that operation, or you do not want to grant it broader access.

Use GitHub Agent Gateway for that gap. The assistant creates a structured Issue in your Gateway fork. GitHub Actions validates the request, your GitHub App performs the registered operation on the target repository, and the result is posted to the same Issue. No personal access token needs to live on your laptop.

**Keep using the direct GitHub integration for everything it already supports. Route only the missing operations—or operations that need a separate execution identity—through your Gateway fork.**

## Contents

- [How it fits your GitHub workflow](#how-it-fits-your-github-workflow)
- [Why Gateway exists](#why-gateway-exists)
- [How it works](#how-it-works)
- [Capabilities](#capabilities)
- [Design principles](#design-principles)
- [Who it is for](#who-it-is-for)
- [Choosing the right path](#choosing-the-right-path)
- [Security and trust boundaries](#security-and-trust-boundaries)
- [Cost and requirements](#cost-and-requirements)
- [Get started](#get-started)
- [Capability status and evidence](#capability-status-and-evidence)
- [Versioning and releases](#versioning-and-releases)
- [Development](#development)


## How it fits your GitHub workflow

Use the connected GitHub integration for everyday repository work. Gateway does not replace it or intercept its requests.

The assistant uses the direct integration whenever it supports the operation and the connected identity is appropriate. It submits an Issue to your Gateway fork only when the operation is missing or should run under your separate GitHub App identity.

```mermaid
flowchart TB
    AI["AI assistant / agent / developer tool"]
    DIRECT["Direct GitHub integration"]
    TARGET["Target GitHub repository"]
    INBOX["Operator's Gateway fork<br/>GitHub Issue Inbox"]
    ACTIONS["Gateway GitHub Actions<br/>Validate · Preview · Apply"]
    APP["Operator-owned GitHub App<br/>Short-lived, target-scoped token"]
    RESULT["Request Issue<br/>Preview · Result · Workflow correlation"]

    AI -->|"Supported everyday operation"| DIRECT
    DIRECT --> TARGET
    AI -->|"Missing capability or separate App identity"| INBOX
    INBOX --> ACTIONS
    ACTIONS -->|"Validate actor, target, operation and policy"| APP
    APP -->|"Execute registered operation"| TARGET
    TARGET -->|"Outcome"| ACTIONS
    ACTIONS --> RESULT
    RESULT -->|"Read through authenticated GitHub access"| AI
```

This is a complementary model: keep the direct integration for supported work and use Gateway only when it adds a capability or a separate execution identity.

## Why Gateway exists

GitHub integrations expose only a subset of the operations available through GitHub's APIs. An agent may be able to manage Issues and pull requests but still be unable to publish a Release, manage labels, inspect rulesets, or dispatch a workflow.

Maintaining a separate integration for every missing operation adds code and credential-management overhead. Giving an agent a broad token is not a safe shortcut.

Gateway provides one reusable execution boundary: the agent requests a registered operation, and Gateway validates and runs it through your GitHub App with permissions limited to the target repository.

## How it works

Fork this repository, configure your GitHub App, authorize trusted request actors, and install the App on the repositories you want to manage. Your fork becomes the Issue Inbox and execution control plane.

1. **Route the request.** Use the direct Connector when it supports the operation and its identity is appropriate. Otherwise, confirm the operation exists in Gateway's capability catalog.
2. **Check the destination.** Verify the Gateway fork, target visibility, and App installation before creating an Issue. A public Gateway may receive requests only for targets confirmed to be public.
3. **Create one request Issue.** Submit the versioned `gateway-request:v1` envelope. Gateway authenticates the Issue author from GitHub event context and checks its trusted-actor policy.
4. **Validate before issuing credentials.** Gateway checks the actor, target, operation, parameters, installation, permissions, and replay state. Duplicate requests are rejected before a token is minted. Accepted requests receive a short-lived installation token scoped to the exact target repository and required permissions.
5. **Verify the result.** Gateway posts the preview and execution result to the same Issue. The agent checks the terminal result and verifies the target state—or the correlated workflow run—before reporting success.

The Issue is the audit record, not a place for credentials. Never include tokens, private keys, passwords, authorization headers, or secret workflow inputs.

## Capabilities

Gateway exposes an explicit capability catalog rather than an unrestricted GitHub API tunnel. The current catalog includes these capability areas:

| Capability area | Examples |
|---|---|
| **Actions and workflows** | Dispatch workflows; inspect and cancel workflow runs; correlate dispatches with target runs |
| **Repository metadata** | Read and update description, Topics, template status, and the repository-level Auto-merge setting |
| **Labels and milestones** | List, create, update, and delete repository label definitions and Issue milestones |
| **Tags and Releases** | Manage Git tags and Releases; upload supported release assets from verified workflow artifacts |
| **Deployments and Environments** | Inspect deployment records and statuses; create, retire, and clean up eligible deployment records; inspect or guarded-delete unused Environments |
| **Governance** | Inspect repository rulesets and perform constrained repository-level ruleset mutations |
| **Pull requests and checks** | Read check-run diagnostics and annotations; create supported inline review comments; update an eligible PR branch from its base |
| **Bounded API access** | Execute registered REST method/path combinations and constrained, repository-bound GraphQL operations |
| **Bootstrap adoption** | Build a pinned, digest-checked adoption plan and apply it through a target-scoped App token; live acceptance is still pending |

The exact operation names, permission requirements, limitations, and evidence status are maintained in the [capability catalog](docs/product/capabilities.md) and its [machine-readable contract](docs/reference/gateway/github-app-capabilities.json). The catalog is authoritative: a feature being listed does not mean every fork has enabled or accepted it. New operations extend this shared catalog through a reviewed implementation, an explicit input and permission contract, and corresponding automated tests; they do not require a separate bespoke integration for each operation.

## Design principles

| Design choice | Benefit |
|---|---|
| **GitHub-native transport and execution** | Requests are GitHub Issues; execution runs in GitHub Actions; results remain in GitHub. |
| **No separate execution server or local runtime** | Operators do not need to deploy or maintain a standalone Gateway server, MCP server, or always-on runner for the default Issue Inbox path. The agent does not need a personal access token stored on its laptop or a local execution environment to perform Gateway operations. |
| **Independent App identity** | Operations run as the operator's GitHub App, not as the assistant's connected user identity. |
| **Short-lived, repository-scoped tokens** | Each execution receives a token limited to one target repository and the operation's required permissions, within the App installation's approved grant. |
| **Explicit capability registry** | Only registered operations and constrained parameter shapes are accepted; Gateway is not an open HTTP, GraphQL, or shell proxy. |
| **Fail-closed validation** | Actor, target, operation, payload, installation, permissions, and replay state are checked before execution. |
| **Auditable lifecycle** | The request, preview, result, and workflow correlation can be followed in GitHub. |
| **Reusable across clients** | Multiple AI agents and developer tools can use the same operator-managed Gateway and capability catalog. |

Gateway does not bypass repository permissions, branch protection, rulesets, environment approvals, or other target-owned policy. It is not a CI replacement, a general-purpose policy engine, or a native ChatGPT tool/MCP endpoint.

### Private target repositories

The public Gateway Issue Inbox is **not eligible for private target repositories**. Do not submit a private repository name, ref, Issue/PR number, SHA, metadata, or operation payload to a public Gateway Issue or comment; a later privacy scrub is not an acceptable boundary. Stop with `PRIVATE_GATEWAY_REQUIRED` unless an explicitly configured private Gateway deployment and private request inbox are available. The private deployment must use its own protected Actions secrets and App installation. Never copy the App private key, JWT, or installation token into a target repository or instruction library.

## Who it is for

**AI-powered Repository Operators & Tool Builders**

- **Repository operators** who use AI to maintain repositories they own or are authorized to administer, and want a controlled way to reach operations beyond their direct integration.
- **Open-source maintainers** who want to separate an assistant's ordinary collaboration access from privileged operations performed through their own GitHub App.
- **AI tool builders** who need a reusable GitHub execution boundary shared by multiple agents or products, rather than a bespoke integration for every API operation.

Gateway is **Personal-first**, **Organization-optional**, and **ownership-independent**. **No Organization is required** for the core repository-scoped workflow; a Personal GitHub account and Personal-owned target repositories are sufficient.
- Organization-specific behavior is enabled only for resources owned by the relevant Organization. Organization Projects v2 is an optional capability, not a requirement for using Gateway.
- The Gateway repository owner does not have to own the target repositories. The App must be installed and authorized on each exact target.

See [Architecture and trust boundaries](docs/product/architecture.md#ownership-principles) for the ownership model.

## Choosing the right path

- **Use the direct GitHub integration** for supported operations when its identity is appropriate.
- **Use Gateway** for missing capabilities or operations that need your separate GitHub App identity.
- **Use another tool or service** for direct tool transport, arbitrary custom APIs, shell execution, or capabilities Gateway intentionally excludes.

Gateway's current request transport is a GitHub Issue Inbox backed by GitHub Actions. It is not automatically added to ChatGPT by installing the repository, and it is not itself a native MCP server. A client needs authenticated access to create and read Issues in the operator's Gateway fork, or it can use the documented CLI adapter. See [ChatGPT integration notes](docs/integrations/chatgpt/README.md) and the [AI agent guide](docs/agent/agent-guide.md).

## Security and trust boundaries

- **Operator-owned credentials:** set `GATEWAY_APP_ID` as an Actions variable and store `GATEWAY_APP_PRIVATE_KEY` only in the Gateway fork's repository Actions secret. The private key must never be copied into any target repository.
- **Trusted request actors:** the Issue author is derived from authenticated GitHub event context and checked against the fork-local trusted actor allowlist.
- **Exact target installation:** the App must be installed on the requested target repository; installation scope is not inferred from Gateway ownership.
- **Least privilege:** each installation token is short-lived, restricted to the exact target repository, and requests only the permissions needed by the selected operation. The App's approved installation grant remains the upper bound.
- **Registered operations only:** the catalog constrains operation names, routes, and payloads. There is no arbitrary API or shell execution.
- **Replay and duplicate protection:** request identity and replay state are checked before token minting; duplicate or replayed requests are rejected without issuing an installation token.
- **Target policy remains authoritative:** Gateway does not elevate the requester's repository role or override repository protections.

**Privacy is enforced before the Issue is created.** A public Gateway may receive requests only for targets verified as public. Private, internal, inaccessible, or unknown targets must use an appropriately private Gateway or a supported direct integration. Automated screening after Issue creation is defense-in-depth; it cannot undo the initial public disclosure.

Read [Architecture](docs/product/architecture.md) and [Fork and operator setup](docs/operator/fork-setup.md) before enabling write capabilities.

## Cost and requirements

The default Issue Inbox path needs no separately hosted service, paid Gateway subscription, or always-on personal machine. It runs on GitHub Actions using your GitHub App installation.

GitHub Actions quotas, plan limits, and applicable billing still apply. Gateway does not make Actions universally free.

## Get started

Choose a next step:

- **Set up your fork:** [Fork and operator setup](docs/operator/fork-setup.md) explains App creation, permissions, installation, and your first safe request.
- **Submit a request:** follow the [User guide](docs/operator/user-guide.md).
- **Connect an agent:** read the [AI agent guide](docs/agent/agent-guide.md) and [Gateway Protocol v1](docs/agent/protocol/gateway-protocol-v1.md).
- **Configure ChatGPT routing:** see [ChatGPT integration notes](docs/integrations/chatgpt/README.md).
- **Install or upgrade a consumer repository:** use the [Gateway lifecycle skill](skills/github-agent-gateway/SKILL.md) and [template bundle](templates/README.md).
- **Explore the design:** see [Capabilities](docs/product/capabilities.md), [Architecture](docs/product/architecture.md), and the [documentation map](docs/README.md).
- **Contribute:** start with [AGENTS.md](AGENTS.md) and [CONTRIBUTING.md](CONTRIBUTING.md).

The [documentation map](docs/README.md) lists the product, operator, agent, and reference documentation.

## Versioning and releases

Gateway product releases use deliberate GitHub Releases backed by immutable version tags, a canonical `VERSION`, and the user-facing [`CHANGELOG.md`](CHANGELOG.md). Not every development tag is a published product release. See the [versioning and release policy](docs/product/release-policy.md) for compatibility rules, upgrade guidance, and the explicit release procedure. This product release process is separate from GH-008 (creating Releases in target repositories) and the optional [Python/PyPI publication workflow](docs/maintainers/python-pypi-release.md).

## Capability status and evidence

Capability status is deliberately evidence-based. The catalog distinguishes live-verified operations from bounded or limited live verification, code implemented but pending acceptance, and capabilities that are not production-enabled.

Evidence collected against the upstream maintainer's App or a particular consumer does not automatically qualify a new fork. Each operator must verify their own App, installation, trusted actor policy, Actions configuration, and target access by completing the [first safe request](docs/operator/fork-setup.md#7-run-a-first-safe-request).

In particular, GH-018 Organization Projects v2 requires an Organization installation with the appropriate Organization Projects permission and still has live acceptance pending. GH-021 Bootstrap repository adoption has code and a defined contract, but live App-backed Preview/Apply acceptance remains pending. Consult the [capability catalog](docs/product/capabilities.md) for the current status rather than assuming availability. The specialized [OpenStrategist Gate 1 target-execution consumer](docs/architecture/openstrategist-target-execution-v1.2.md) is a separate owner-delegated v1.2 path; it is not a generic Gateway capability and remains bounded to the registered cohort and two explicit target actions.

## Maintainer-only Personal Projects workflow

The separate personal-account Projects v2 provisioner is a maintainer-only exception. It is not GH-018, is not part of the general forkable Issue Inbox capability, and must not be copied into a normal Gateway fork. See the [Projects v2 guide](docs/maintainers/projects-v2.md) for that separate upstream workflow.

## Development

Python 3.12+. The core Gateway uses the Python standard library; the OpenStrategist Gate 1 execution consumer uses the pinned JSON Schema validation dependency in `requirements-target-execution.txt`. Catalog and consumer changes should include tests for request validation, permission requirements, execution behavior, and relevant failure or replay cases.

```bash
python3 -m unittest discover -s tests -v
```

All contributions enter through a pull request. See [Contributing](CONTRIBUTING.md) and [Agent guidance](AGENTS.md).
