# Gateway API execution reference

This document describes the implementation contract behind the end-user [User guide](../operator/user-guide.md) and [Agent guide](../agent/agent-guide.md).

## Transport

The first production transport is a GitHub Issue Inbox hosted by the operator's Gateway fork. The Issue title must start with `[Gateway Request]`; the Issue body begins with `gateway-request:v1` and then contains the JSON envelope defined in `schemas/gateway-request-v1.schema.json`.

The Preview workflow is triggered by an opened Issue. It rejects pull requests, validates the actor and request, and dispatches the Apply workflow. Apply re-fetches the Issue and verifies its author, open state, body digest, request ID, and replay state before minting an App token.

## Request envelope

The exact top-level request fields are:

```json
{
  "schema_version": 1,
  "request_id": "gateway-20261208-0001",
  "operation": "rest.labels.create",
  "target": {
    "repository": "owner/repository"
  },
  "params": {
    "name": "agent-triage",
    "color": "1d76db",
    "description": "Issues triaged by an authorized agent"
  }
}
```

There is no caller-supplied actor, API host, URL, Authorization header, App ID, private key, or token. Actor identity is derived from the authenticated GitHub Issue event and checked against the Gateway fork's policy file. The JSON Schema validates the outer envelope; `gateway/api_contract.py` enforces operation-specific parameter keys and values.

## Registered capability groups

The machine-readable catalog is [docs/gateway/github-app-capabilities.json](../reference/gateway/github-app-capabilities.json). The current registry groups operations as follows:

| Capability | Operation family |
|---|---|
| GH-001 | `workflow.dispatch` |
| GH-002 | `workflow.run.get`, `workflow.run.cancel` |
| GH-003 | `rest.request` over the bounded REST endpoint catalog |
| GH-004 | `graphql.request` with repository-bound queries and reviewed mutations |
| GH-005 | `rest.refs.delete` |
| GH-006 | `rest.labels.*` |
| GH-007 | `rest.tags.*` |
| GH-008 | `rest.releases.*` |
| GH-009 | `rest.check_runs.list` |
| GH-010 | `rest.deployments.list`, `rest.deployment_statuses.list` |
| GH-012 | `rest.repository.metadata.get`, `rest.repository.metadata.update` (Description, Topics, and boolean `is_template`) |
| GH-013 | `rest.rulesets.list`, `rest.rulesets.get`, `rest.branch_protection.get` |
| GH-014 | `rest.rulesets.create/update/delete` (repository-scoped; live E2E verified) |
| GH-016 | `rest.pull_request.review_comment.create` |
| GH-017 | `rest.milestones.list/create/update/delete` (repository-scoped; live E2E verified including post-delete absence read-back) |
| GH-018 | `graphql.projects.*` for organization-owned Projects v2 only (code implemented; live Organization acceptance pending) |

A group name does not imply that every conceivable endpoint in that GitHub resource family is supported. GH-014 currently exposes repository ruleset create/update/delete only; it does not expose arbitrary repository settings, organization rulesets, or enterprise governance. GH-017 exposes the registered milestone lifecycle. GH-018 is organization-scoped and is not available for personal Projects. Consult the exact operation registry and capability evidence.

GH-012 metadata updates accept only explicitly supplied `description`, `topics`, and boolean `is_template` fields. The executor preserves omitted fields and reads back every requested value before returning `ok`; it is not a general repository-settings endpoint.

## Permission resolution and token lifecycle

The executor resolves permissions from the registered operation or exact REST method/path descriptor. The App token is scoped to the exact target repository and minimum required permissions, no greater than the approved App installation grant. It is created inside the Gateway Apply job and is not exposed to the target, client, agent, Issue, artifact, or log.

A missing App permission or installation does not cause a retry with a broader token. The App registration and installation must be updated by the operator, and the installation owner must approve permission changes. Artifact-backed Release asset upload (`rest.releases.asset_upload_from_artifact`) requires Actions: read and Contents: write so the executor can verify the exact successful target run, artifact, file path, and SHA-256 before uploading.

## REST and GraphQL constraints

- REST methods and paths must match a registered descriptor. Paths are relative to the selected repository; absolute URLs, `/repos/...`, traversal, unsupported methods, and unregistered endpoints are rejected.
- REST query/body keys are endpoint-specific and size-bounded. Credential-like keys are rejected.
- GraphQL queries are named, bounded, and rooted at the exact target repository. Unbounded connections, introspection, arbitrary organization/user roots, and unsupported operations fail closed.
- Mutations are limited to reviewed root fields, bind the target repository node ID, and use root-specific minimum permissions.
- GraphQL POSTs and non-idempotent writes are not blindly retried.

## Result semantics

The result comment begins with `gateway-result:v1` and contains the protocol result envelope. Status values are `ok`, `dispatched`, `already_dispatched`, `partial`, and `error`.

A preview comment is not a result. A workflow dispatch is not a successful workflow conclusion. A mutation response may remain ambiguous if the remote write succeeded but result publication failed; inspect the target resource before retrying.

## Fork-specific configuration

The fork owner must configure `GATEWAY_APP_ID` as a repository Actions variable and `GATEWAY_APP_PRIVATE_KEY` as a repository Actions secret, plus their own trusted actor IDs and target installations. No upstream App registration, secret, actor allowlist, or installation is inherited by a fork. See [Fork setup](../operator/fork-setup.md) and [GitHub App permissions](../reference/gateway/github-app-permissions.md).
