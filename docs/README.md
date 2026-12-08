# Documentation

This index is the entry point. Choose the section that matches the work you need to do; documents are grouped by audience and lifecycle, not by implementation history.

## Product and evaluation

For people deciding whether the Gateway solves their problem, and reviewers who need to understand its boundaries:

- [Product capabilities](product/capabilities.md) — supported operations, permission requirements, and evidence status.
- [Architecture](product/architecture.md) — trust boundaries, request lifecycle, and execution model.
- [Gateway API execution](product/gateway-api-execution.md) — API-backed execution details and constraints.

## Operating a Gateway

For the person who owns a fork and configures its GitHub App, policies, and target repositories:

- [Fork and operator setup](operator/fork-setup.md) — create/configure the App, install it, authorize actors, and run a first safe request.
- [User guide](operator/user-guide.md) — submit requests and interpret results.
- [Troubleshooting](operator/troubleshooting.md) — diagnose setup and execution failures.

## Agent and client integration

For agent authors and client/adapter developers:

- [Agent guide](agent/agent-guide.md) — request construction, safe usage, and result handling.
- [Gateway protocol v1](agent/protocol/gateway-protocol-v1.md) — machine-readable request and response protocol.
- [ChatGPT integration](integrations/chatgpt/README.md) — how the GitHub Connector and Gateway coexist; this is not a native ChatGPT-to-Gateway connection.

## Reference catalogs

For implementers who need exact capability and permission inventories:

- [Gateway reference](reference/gateway/README.md) — GitHub API endpoint catalog, App capabilities, and permission mapping.
- [Agent capability inventory](reference/agent-capabilities/README.md) — provider-specific agent capability inventory.

## Contributing and maintaining

- [Branch naming policy](contributing/branch-naming-policy.md) — branch naming requirements.
- [Commit message policy](contributing/commit-message-policy.md) — commit title and message requirements.
- [Projects v2 maintainer workflow](maintainers/projects-v2.md) — narrow upstream-maintainer-only provisioner; not a general fork capability.

## Legacy workflows — not the current Gateway setup

These documents describe separate or transitional workflows. They are retained only where they explain code or installations that may still exist; do not use them to install or operate the current Issue Inbox Gateway.

- [Task Runner quick start](legacy/task-runner/quick-start.md) — repository-local agent-task:v1 workflow, separate from the Gateway API.
- [Target repository setup](legacy/task-runner/target-repository-setup.md) — installs the Task Runner into a target repository.
- [Task Runner command contract](legacy/task-runner/command-contract.md) — agent-task:v1; not gateway-request:v1.
- [Task Runner removal](legacy/task-runner/removal.md) — removes the repository-local Task Runner.
- [Privileged operations](legacy/administrative-workflows/privileged-operations.md) — older fixed-operation workflows; not the generic Issue Inbox API.
- [Repository operations](legacy/administrative-workflows/repository-operations.md) — transitional compatibility workflow documentation.

## Protocol and lifecycle boundaries

The repository contains distinct execution paths. agent-task:v1, agent-admin:v1, and gateway-request:v1 are different protocols with different markers, workflows, credentials, and execution boundaries. Do not mix their setup instructions or assume one workflow installs another.
