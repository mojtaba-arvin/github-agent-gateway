# Gateway API execution reference

This document describes the implementation contract behind the end-user [User guide](../operator/user-guide.md) and [Agent guide](../agent/agent-guide.md).

## Transport

The first production transport is a GitHub Issue Inbox hosted by the operator's Gateway fork. The Issue title must start with `[Gateway Request]`; this is a reserved machine-generated transport title and is exempt from the human-authored [Issue title policy](../contributing/issue-title-policy.md). The Issue body begins with `gateway-request:v1` and then contains the JSON envelope defined in `schemas/gateway-request-v1.schema.json`.

The Preview workflow is triggered by an opened Issue. It rejects pull requests, validates the actor and request, persists the initial queue record, and dispatches the queue worker as a wake-up hint. The scheduled queue scan is the durable recovery path. The serialized queue worker leases one eligible request and invokes the reusable Apply workflow. Apply re-fetches the Issue and verifies its author, open state, body digest, request ID, and replay state before minting an App token.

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
| GH-003 | `rest.request` over the bounded REST endpoint catalog, including read-only check-suite run listing |
| GH-004 | `graphql.request` with repository-bound queries and reviewed mutations |
| GH-005 | `rest.refs.delete` |
| GH-006 | `rest.labels.*` |
| GH-007 | `rest.tags.*` |
| GH-008 | `rest.releases.*` |
| GH-009 | `rest.check_runs.list` |
| GH-010 | `rest.deployments.list`, `rest.deployment_statuses.list` |
| GH-012 | `rest.repository.metadata.get`, `rest.repository.metadata.update` (Description, Topics, and boolean `is_template`) |
| GH-024 | `rest.repository.auto_merge.update` (repository-level Auto-merge capability only; strict boolean and read-back) |
| GH-027 | `rest.repository.merge_settings.update` (allowlisted merge-method booleans only; strict partial updates and read-back) |
| GH-029 | `rest.pull_requests.auto_merge.enable` (fixed, guarded per-PR GraphQL mutation; exact head precondition and independent read-back) |
| GH-013 | `rest.rulesets.list`, `rest.rulesets.get`, `rest.branch_protection.get` |
| GH-014 | `rest.rulesets.create/update/delete` (repository-scoped; live E2E verified) |
| GH-016 | `rest.pull_request.review_comment.create` |
| GH-017 | `rest.milestones.list/create/update/delete` (repository-scoped; live E2E verified including post-delete absence read-back) |
| GH-018 | `graphql.projects.*` for organization-owned Projects v2 only (code implemented; live Organization acceptance pending) |
| GH-019 | `rest.environments.list`, `rest.environments.get`, `rest.environments.delete` (repository-scoped; delete is guarded and destructive) |
| GH-021 | `bootstrap.adoption` modes `template_update_preview`, `template_update_apply`, and read-only `repository_admin_audit`; the audit binds an exact merged PR and merge SHA and requires Contents:read, Pull requests:read, and Administration:read |

GH-008 release publication requests `return_run_details=true` on the tag-bound workflow dispatch and validates the returned run ID plus canonical API/HTML URLs. It then reads and polls only that exact run ID, retrying bounded 404 visibility delays and incomplete metadata responses without repeating the dispatch mutation. Missing identity fields are treated as eventual-consistency gaps; conflicting non-empty repository, workflow, request-correlation, tag-branch, source-SHA, or run-URL fields fail closed. After terminal success, Gateway inventories the named artifact. If an accepted tag/ref/dispatch sequence ends as `RESULT_UNCONFIRMED`, read-only reconciliation verifies the exact annotated tag, dispatch run, named artifact, published Release, and SHA-256 digests for every uploaded asset. A fully verified publication resolves as `published` with `retry_authorized=false`; it never authorizes another dispatch. Existing tag-push and explicitly reconciled predecessor paths retain their separate exact-run checks.

GH-005 linked-work preflight does not enumerate the repository's full Issues collection. It performs repository-scoped, bounded GitHub Search queries for the exact branch name and expected SHA (`is:issue is:open`, `per_page=20`), validates every result's repository URL, and fails closed if results are incomplete or truncated. The exact machine-state-index exception remains unchanged.

A group name does not imply that every conceivable endpoint in that GitHub resource family is supported. GH-014 currently exposes repository ruleset create/update/delete only; it does not expose arbitrary repository settings, organization rulesets, or enterprise governance. GH-017 exposes the registered milestone lifecycle. GH-018 is organization-scoped and is not available for personal Projects. Consult the exact operation registry and capability evidence.

GH-012 metadata updates accept only explicitly supplied `description`, `topics`, and boolean `is_template` fields. The executor preserves omitted fields and reads back every requested value before returning `ok`; it is not a general repository-settings endpoint. GH-024 separately exposes only repository-level `allow_auto_merge` through `rest.repository.auto_merge.update`, with optional `delete_branch_on_merge` retained for backward compatibility. GH-027 exposes `rest.repository.merge_settings.update` for the four allowlisted merge-method booleans `allow_merge_commit`, `allow_rebase_merge`, `allow_squash_merge`, and `delete_branch_on_merge`; at least one field is required, omitted fields are preserved, and exact read-back is mandatory. GH-027 never changes `allow_auto_merge`. Neither operation enables Auto-merge on individual pull requests. GH-021 `repository_admin_audit` is a separate read-only mode: it binds an exact merged PR and merge SHA, reads the manifest at that commit, verifies target repository settings, active rulesets, and default-branch protection, and returns `MATCH`, `NEEDS_UPDATE`, `NOT_CONFIGURED`, `FORBIDDEN`, or `UNKNOWN`. It never calls GH-024 or writes any target state.

GH-005 supports two batch-compatible modes. For small or independently scheduled work, the Issue Inbox accepts the legacy pinned batch-authorization reference on each `rest.refs.delete` child; each branch still receives its own queue lease and Apply result. For large public-repository cleanups, use the dedicated [single-run batch workflow](../reference/gateway/branch-cleanup-batch.md): one closed, digest-pinned authorization Issue covers up to 100 refs in one public target owned by the Gateway owner, and one owner-authored Gateway `workflow.dispatch` request supplies its Issue number and exact body digest. The protected dispatcher injects the source request and trusted human identity; the workflow verifies the Gateway App run actor and owner identity before minting one target-repository-scoped App token. Shared inventories are read once, exact refs are revalidated, GraphQL proofs and mutations run in chunks of 10, and the result records a verified outcome per ref. Private target identifiers and payloads must use a private Gateway inbox, never the public batch workflow. The batch workflow is not atomic; it explicitly reports partial completion and never blindly replays a ref. The single-ref `rest.refs.delete` contract remains backward compatible. See [GH-005 Batch Authorization](../security/gh005-batch-authorization.md).

GH-019 supports Environment listing and inspection plus guarded deletion only; it does not expose Environment create/update. Listing and inspection require Actions: read. Deletion additionally requires Administration: write, Deployments: read, and Contents: read, exact `updated_at` and `config_sha256` preconditions, explicit confirmation that protection rules and Environment secrets/variables will be removed, a complete default-branch workflow/template reference scan, zero remaining Deployment records, and post-delete 404 read-back. Secret plaintext is never read or returned.

## Permission resolution and token lifecycle

The executor resolves permissions from the registered operation or exact REST method/path descriptor. Ordinary App tokens are scoped to the exact target repository and minimum required permissions, no greater than the approved App installation grant. GH-023 is the only installation-wide metadata:read exception, isolated to the protected inventory operation. It is created inside the Gateway Apply job and is not exposed to the target, client, agent, Issue, artifact, or log.

A missing App permission or installation does not cause a retry with a broader token. The App registration and installation must be updated by the operator, and the installation owner must approve permission changes. Artifact-backed Release asset upload (`rest.releases.asset_upload_from_artifact`) requires Actions: read and Contents: write so the executor can verify the exact successful target run, artifact, file path, and SHA-256 before uploading.

## REST and GraphQL constraints

- REST methods and paths must match a registered descriptor. Paths are relative to the selected repository; absolute URLs, `/repos/...`, traversal, unsupported methods, and unregistered endpoints are rejected.
- REST query/body keys are endpoint-specific and size-bounded. Credential-like keys are rejected.
- GraphQL queries are named, bounded, and rooted at the exact target repository. Unbounded connections, introspection, arbitrary organization/user roots, and unsupported operations fail closed.
- Mutations are limited to reviewed root fields, bind the target repository node ID, and use root-specific minimum permissions.
- GraphQL POSTs and non-idempotent writes are not blindly retried.

## Result semantics

The result comment begins with `gateway-result:v1` and contains the protocol result envelope. Result statuses include `ok`, `dispatched`, `already_dispatched`, `partial`, and `error`; the Issue Inbox also publishes `failed` when the Apply workflow itself cannot produce a protocol result.

For `workflow.dispatch`, when GitHub returns an exact `workflow_run_id`, Gateway reads only that run ID and retries only HTTP 404 visibility delays for at most five reads, one second apart. A persistent 404 or any non-404 read error remains `result_unconfirmed` with the run ID retained and `retry_authorized=false`; the dispatch POST is never repeated. The run must still match the exact repository, workflow ID/path, `workflow_dispatch` event, target SHA/ref, and canonical run URL before Gateway reports `dispatched`. The sanitized result includes `readback_attempts`; an unconfirmed read also includes `readback_http_status` when the transport exposes it, never a raw response body.

A preview comment is not a result. A workflow dispatch is not a successful workflow conclusion. A mutation response may remain ambiguous if the remote write succeeded but result publication failed; inspect the target resource before retrying.

Apply publishes a sanitized terminal failure result when execution fails. It closes the source Issue only after that result comment is successfully published and the shared lifecycle policy classifies the executor outcome as deterministic and non-retryable (`EXECUTOR_REJECTED`, `VALIDATION_FAILED`, `NOT_FOUND`, `FORBIDDEN`, `UNAUTHENTICATED`, or `CONFLICT`). Rate-limited/retryable, ambiguous post-write, unclassified, and pre-execution failures remain open for reconciliation. Successful result publication uses the shared status policy (`ok` and explicit `cancelled` only). Close steps use an explicit `always()` status check and require successful publication; GitHub Actions otherwise applies an implicit `success()` condition after a failed execution step.

Failure results include a stable category, HTTP status when available, fixed execution stage, accepted GitHub permissions when supplied by GitHub, a retryability hint, and a bounded remediation summary. Raw API response bodies, request payloads, and credentials are never copied into the Issue. Categories distinguish `NOT_FOUND`, `FORBIDDEN`, `UNAUTHENTICATED`, `RATE_LIMITED`, `CONFLICT`, `VALIDATION_FAILED`, `UPSTREAM_ERROR`, and transport/internal failures. Retryability is diagnostic, not permission to replay a mutation: inspect the target state and operation preconditions before any new request. Gateway never retries a write by broadening permissions.

## Rate-limit diagnostics and recovery

The executor classifies primary and secondary GitHub API rate limits separately from ordinary permission-denied 403 responses. On an explicit 403/429 rate-limit rejection, it records only the allowlisted response headers: `x-ratelimit-limit`, `x-ratelimit-remaining`, `x-ratelimit-used`, `x-ratelimit-reset`, `x-ratelimit-resource`, and `retry-after`. Authorization headers, raw response bodies, and request payloads are never copied to logs or Issues.

Retry time is computed in this order: `retry-after`, primary-limit `x-ratelimit-reset` when remaining is zero, then a minimum one-minute exponentially increasing delay when GitHub supplies neither. Explicit rate-limit rejections are not retried early by the HTTP client. Automatic queueing is allowed only when the current request was rejected before any write succeeded in that operation. If an earlier write may have succeeded, the rate limit is reported with its retry metadata but automatic replay is withheld. Ambiguous transport failures and 5xx responses are not replayed as mutations.

Preview persists an initial `gateway-queue:v1` record and dispatches the queue workflow only as a wake-up hint. The same serialized queue worker handles initial admissions and explicitly safe rate-limit retries; it leases one request at a time and invokes reusable Apply. The scheduled scan is the durable recovery path if a wake-up is coalesced or unavailable.

After Apply publishes a result, the queue scanner recomputes the source Issue's request digest and matches only a `github-actions[bot]`-authored result header with the exact request ID on that same Issue. The result Workflow run URL must identify the exact Gateway queue workflow in the same repository (and, for new leases, match the persisted queue run ID). It then updates the authoritative queue marker with the terminal Apply status, result comment reference, workflow run URL, and publication time. It scans closed as well as open Issues because terminal Apply results may close the source Issue before reconciliation. The discovery label is removed after a terminal result is recorded; the Issue comments remain the audit history.

An expired lease is reconciled against the exact queue workflow run recorded when the lease was created. An explicitly active run receives a bounded lease extension. A completed, unavailable, mismatched, or otherwise unverifiable run without a matching result moves to `manual_review`; it is never blindly replayed. A later matching result can still reconcile a manual-review record. Conflicting result comments and partial outcomes fail closed. Explicit rate-limit retries remain allowed only when the executor proves that no write succeeded, and are capped at six attempts. Permission failures and ambiguous post-write/transport failures are not queued.

The queue worker's GitHub Actions token is limited to Gateway-owned Issue/queue bookkeeping and Actions run inspection. Target operations continue to use a short-lived, single-repository App token with the operation's exact minimum permissions. Queueing never broadens App permissions or changes target repository policy. See [ADR-0002](../architecture/decisions/ADR-0002-request-lifecycle-reconciliation.md) for the accepted lifecycle decision.

## Fork-specific configuration

The fork owner must configure `GATEWAY_APP_ID` as a repository Actions variable and `GATEWAY_APP_PRIVATE_KEY` as a repository Actions secret, plus their own trusted actor IDs and target installations. No upstream App registration, secret, actor allowlist, or installation is inherited by a fork. See [Fork setup](../operator/fork-setup.md) and [GitHub App permissions](../reference/gateway/github-app-permissions.md).


## GH-023 — Public personal-owner installation inventory

`rest.installation.repositories.list` is the only registered exception to the usual one-repository installation-token scope. It requires `metadata:read` only and is limited to a verified personal owner. The protected workflow derives the requester ID/login from the re-fetched Gateway Issue and requires the requested owner to match both. The exact public target repository must resolve to that owner and appear in the same App installation inventory.

The GH-023-only token is minted inside the protected Apply job with the owner selected from the validated actor login and without a `repositories` restriction; no other operation can select this scope. It remains in the Gateway job and is never exposed to the target, Issue, artifact, or log. The executor paginates `GET /installation/repositories` to completion, rejects duplicate IDs, inconsistent totals, unexpected pagination links, and truncation, then filters in memory to explicitly public repositories owned by the authenticated actor. Private/internal and unknown-visibility records are never copied into result data, logs, comments, or artifacts. No unfiltered counts or raw API payloads are returned. The result includes only public owner repository IDs/locators, owner identity, default branch, archived/disabled state, observation timestamp, and non-secret installation identity.

This operation is read-only and never modifies a source repository. Live acceptance is required before GH-023 is marked production-verified.

GH-005 treats machine-maintained pending-work indexes as non-blocking only when the Issue is authored by `github-actions[bot]` and has the exact `bootstrap:state` or `gateway:state` label. Human-authored Issues and unlabelled bot Issues that reference a branch or SHA still block deletion. The executor reports the count of excluded state-index Issues as sanitized preflight evidence.
