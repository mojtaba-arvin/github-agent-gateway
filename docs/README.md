# Documentation

This index is the entry point. Choose the section that matches the work you need to do; documents are grouped by audience and lifecycle, not by implementation history.

## Product and evaluation

For people deciding whether the Gateway solves their problem, and reviewers who need to understand its boundaries:

- [Product capabilities](product/capabilities.md) — supported operations, permission requirements, and evidence status.
- [Architecture](product/architecture.md) — trust boundaries, request lifecycle, and execution model.
- [Gateway product release policy](product/release-policy.md) — versioning, compatibility, changelog, and product release procedure.
- [Gateway changelog](../CHANGELOG.md) — user-facing history of product changes.
- [Gateway API execution](product/gateway-api-execution.md) — API-backed execution details and constraints.
- [Execution and CI capacity decision](product/execution-capacity-decision.md) — no standalone Runtime; current agent/CI workflow and constraints for any no-cost capacity experiment.

## Operating a Gateway

For the person who owns a fork and configures its GitHub App, policies, and target repositories:

- [Fork and operator setup](operator/fork-setup.md) — create/configure the App, install it, authorize actors, and run a first safe request.
- [User guide](operator/user-guide.md) — submit requests and interpret results.
- [Troubleshooting](operator/troubleshooting.md) — diagnose setup and execution failures.

## Agent and client integration

For agent authors and client/adapter developers:

- [Agent guide](agent/agent-guide.md) — request construction, safe usage, and result handling.
- [Gateway protocol v1](agent/protocol/gateway-protocol-v1.md) — machine-readable request and response protocol.
- [Gateway Instance Discovery](agent/protocol/gateway-instance-discovery.md) — operator-selected Gateway identity, fail-closed qualification, and the Bootstrap child handshake.
- [ChatGPT integration](integrations/chatgpt/README.md) — how the GitHub Connector and Gateway coexist; this is not a native ChatGPT-to-Gateway connection.
- [OpenStrategist evidence intake](integrations/openstrategist-evidence-intake.md) — zero-touch read-only App installation, scheduled public-repository discovery, and the staged collection boundary.

## Reference catalogs

For implementers who need exact capability and permission inventories:

- [Gateway reference](reference/gateway/README.md) — GitHub API endpoint catalog, App capabilities, and permission mapping.
- [Agent capability inventory](reference/agent-capabilities/README.md) — provider-specific agent capability inventory.

## Architecture decisions

- [ADR-0001: Control-plane quota isolation](architecture/decisions/ADR-0001-gateway-control-plane-quota-isolation.md) — separate Gateway bookkeeping from target execution.
- [ADR-0002: Request lifecycle reconciliation](architecture/decisions/ADR-0002-request-lifecycle-reconciliation.md) — terminal result reconciliation, lease recovery, and retry safety.
- [ADR-0003: Bounded sequential queue batches](architecture/decisions/ADR-0003-bounded-sequential-queue-batches.md) — five-request FIFO batches, staggered leases, and sanitized queue telemetry.
- [ADR-0004: Target workflow lifecycle](architecture/decisions/ADR-0004-target-workflow-lifecycle.md) — independent target-run state, exact correlation, target-scoped observation, and no-blind-replay.
- [ADR-0005: Queue observability and manual review](architecture/decisions/ADR-0005-queue-observability-and-manual-review.md) — scan-cost metrics, a durable manual-review index, and evidence-first optimization.
- [ADR-0006: Product release lifecycle](architecture/decisions/ADR-0006-gateway-product-release-lifecycle.md) — SemVer, user-facing changelog, deliberate GitHub Releases, and separation from software completion.
- [ADR-0007: App API capacity efficiency](architecture/decisions/ADR-0007-app-api-capacity-efficiency.md) — reduce GitHub API demand while preserving complete queue and recovery diagnostics.
- [ADR-0008: API and Actions capacity management](architecture/decisions/ADR-0008-api-and-actions-capacity-management.md) — keep provider resource budgets separate and production admission fail-closed until measured.
- [ADR-0009: Gateway delivery finalization boundary](architecture/decisions/ADR-0009-gateway-delivery-finalization-boundary.md) — define the durable handoff and terminal evidence boundary for Gateway work.
- [ADR-0010: Durable batch envelopes](architecture/decisions/ADR-0010-durable-batch-envelopes.md) — represent bounded read-only subrequests in one digest-bound, recoverable batch envelope.

## Contributing and maintaining

- [Issue title policy](contributing/issue-title-policy.md) — Conventional Issue Titles, reserved Gateway transport prefixes, and validation.
- [Branch naming policy](contributing/branch-naming-policy.md) — branch naming requirements.
- [Commit message policy](contributing/commit-message-policy.md) — commit title and message requirements.
- [Projects v2 maintainer workflow](maintainers/projects-v2.md) — narrow upstream-maintainer-only personal-account provisioner; not GH-018 or a general fork capability.
- [Python/PyPI release](maintainers/python-pypi-release.md) — separate opt-in release path, approval boundary, and publication evidence.

Privileged repository API operations use the central Gateway Issue Inbox and registered operation catalog. The repository-local task runner remains read-only.

## Architecture

- [Reconciliation](architecture/reconciliation.md) — typed reasons, bounded read-only verification, idempotent owner notices, and resolution metrics.
