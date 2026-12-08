# Documentation map

Do **not** read every document. Start with the path for your role below. The repository contains one current product path (the GitHub App-backed API Gateway) plus older, separate task-runner and privileged-operation workflows. They are documented separately because their transports, credentials, and security boundaries are not interchangeable.

## Choose your role

| You are… | Start here | Read next only when needed |
|---|---|---|
| **Trying to decide whether to use Gateway** | [Project overview](../README.md) | [Capabilities](capabilities.md), [ChatGPT integration notes](integrations/chatgpt/README.md) |
| **The operator setting up your own Gateway fork** | [Fork and operator setup](fork-setup.md) | [Capability catalog](capabilities.md), [Troubleshooting](troubleshooting.md), [Architecture](architecture.md) |
| **A person submitting requests to an existing Gateway** | [User guide](user-guide.md) | [Capability catalog](capabilities.md), [Troubleshooting](troubleshooting.md) |
| **An AI agent or client authoring requests** | [Agent guide](agent-guide.md) | [Protocol v1](protocol/gateway-protocol-v1.md), [Request schema](../schemas/gateway-request-v1.schema.json), [Capability catalog](capabilities.md) |
| **Building or maintaining a client/adapter** | [Protocol v1](protocol/gateway-protocol-v1.md) | [API execution reference](gateway-api-execution.md), [Architecture](architecture.md), [Capability contracts](gateway/README.md) |
| **Reviewing security or architecture** | [Architecture and trust boundaries](architecture.md) | [API execution reference](gateway-api-execution.md), [GitHub App permissions](gateway/github-app-permissions.md), [Capability contracts](gateway/README.md) |
| **Contributing to this repository** | [AGENTS.md](../AGENTS.md) and [CONTRIBUTING.md](../CONTRIBUTING.md) | [Branch naming](branch-naming-policy.md), [Commit messages](commit-message-policy.md) |

## Current product: GitHub App-backed API Gateway

These documents describe the supported Issue Inbox → Gateway Actions → GitHub App execution path.

### Adoption and operation

| Document | Intended reader | Purpose |
|---|---|---|
| [Fork and operator setup](fork-setup.md) | Gateway operator | Create an independent GitHub App, configure the fork, authorize actors, install the App, and run a first safe request |
| [User guide](user-guide.md) | Authorized requester | Submit a request, understand its lifecycle, and verify the result |
| [Agent guide](agent-guide.md) | AI agent / agent integrator | Decide when to use Gateway and construct safe, valid requests |
| [Troubleshooting](troubleshooting.md) | Operator / requester | Diagnose validation, permissions, workflow, and ambiguous-result failures |
| [ChatGPT integration notes](integrations/chatgpt/README.md) | ChatGPT user / agent | Explain the current ChatGPT-to-Issue-Inbox path and its prerequisites |

### Technical reference

| Document | Intended reader | Authority / purpose |
|---|---|---|
| [Architecture](architecture.md) | Maintainer / security reviewer | Trust boundaries, identity, credential custody, and execution lifecycle |
| [Capability catalog](capabilities.md) | Operator / agent / reviewer | Human-readable capability and evidence summary |
| [API execution reference](gateway-api-execution.md) | Gateway developer | Detailed executor, token, REST, GraphQL, and result semantics |
| [Protocol v1](protocol/gateway-protocol-v1.md) | Client / adapter developer | Provider-neutral request and result contract |
| [Gateway capability contracts](gateway/README.md) | Gateway developer / reviewer | Machine-readable capability and endpoint inventories |
| [GitHub App permission map](gateway/github-app-permissions.md) | Operator / security reviewer | GitHub App permission requirements and rationale |
| [Agent capability requirements](agent-capabilities/README.md) | Agent/tool designer | Proposed provider-neutral requirements; not a claim that every requirement is implemented |

### Provider-specific evidence

- [ChatGPT GitHub Connector inventory](integrations/chatgpt/github-connector-capabilities.json) — dated observation of Connector capabilities; not a permanent guarantee of availability in every account or session.
- [Developer Agent capability requirements](agent-capabilities/developer-agent-capabilities.json) — proposal/status is recorded inside the JSON; it is not the Gateway's implemented capability list.

## Separate and legacy workflows — do not confuse with the current API Gateway

The following documents describe different execution models. They are not alternate setup instructions for the central GitHub App Issue Inbox.

| Document | Intended reader | Status / boundary |
|---|---|---|
| [Quick start](quick-start.md) | Owner of a repository-local task runner | Separate task-v1 workflow for repository-local inspect/test/build execution; not the API Gateway request path |
| [Target repository setup](target-repository-setup.md) | Maintainer enabling that task runner | Installs a target-local workflow and task scripts; separate from installing the Gateway App |
| [Task contract](command-contract.md) | Task-runner / adapter developer | Defines the agent-task:v1 contract, not the gateway-request:v1 contract |
| [Repository operations](repository-operations.md) | Maintainer of older target-local templates | Transitional compatibility documentation; not the architecture for new privileged capabilities |
| [Privileged operations](privileged-operations.md) | Maintainer of older fixed-operation workflows | Separate legacy contracts; not the generic Issue Inbox API |
| [Removal](removal.md) | Owner removing the repository-local task runner | Cleanup instructions for that separate task-runner installation |
| [Projects v2](projects-v2.md) | Upstream maintainer only | Narrow, maintainer-specific provisioning workflow; not a general fork capability |

**Important:** agent-task:v1, agent-admin:v1, and gateway-request:v1 are different protocols with different execution and credential boundaries. Do not mix their markers, workflows, secrets, or setup instructions. New product-facing Gateway usage should follow the current API Gateway path unless a task explicitly calls for one of the separate workflows above.

## Repository contribution policies

| Document | Intended reader | Purpose |
|---|---|---|
| [Branch naming policy](branch-naming-policy.md) | Contributor / automation | Allowed branch naming format |
| [Commit message policy](commit-message-policy.md) | Contributor / automation | Conventional Commit requirements |

Root-level [AGENTS.md](../AGENTS.md) and [CONTRIBUTING.md](../CONTRIBUTING.md) are the entry points for repository contribution rules.

## Documentation maintenance rules

- Every document must have one primary audience and one stated purpose.
- Product onboarding documents must link to the next step, not repeat the full technical reference.
- User-facing guides explain what to do; reference documents define exact contracts.
- Machine-readable schemas and registries are authoritative for request shape and executable capability availability.
- Dated provider inventories are observations, not promises of permanent provider behavior.
- Separate/legacy workflows must remain visibly labeled and must never be presented as the current Gateway setup.
- When a workflow or protocol is retired, update this map and its references in the same change.
