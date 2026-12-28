# ADR-0006: Asynchronous Apply dispatch and short queue-drain critical sections

- Status: Accepted
- Date: 2026-12-16
- Owners: Gateway maintainers
- Related: [ADR-0002](ADR-0002-request-lifecycle-reconciliation.md), [ADR-0003](ADR-0003-bounded-sequential-queue-batches.md), [Issue #6746](https://github.com/mojtaba-arvin/github-agent-gateway/issues/6746)

## Context

The durable Issue Inbox queue admitted a bounded batch of up to five requests, then invoked the reusable Apply workflow as a matrix inside the queue-drain run. The queue workflow also ran a separate target-lifecycle observer job. Because the queue workflow holds a repository-wide concurrency group, the parent drain remained active until every child Apply and observer job reached a terminal state.

A single queued or slow child therefore held the serialized queue scan, even when other child requests had completed or targeted independent repositories. This created head-of-line blocking and delayed admission of unrelated due requests. The queue's durable Issue markers, leases, request digests, and per-target concurrency already provide the boundaries needed to run child Apply workflows independently; the queue parent does not need to wait for their execution.

## Decision

### 1. Keep the durable FIFO and bounded admission rules

- Gateway Issues and workflow-authored queue markers remain the source of truth.
- Each scan leases at most five eligible requests and selects at most one request per target repository.
- The five-request bound, creation-order selection, duplicate detection, and retry/lease rules from ADR-0003 remain unchanged.
- The queue scanner must not admit another request for a target while that target already has an active dispatch lease.

### 2. Dispatch each Apply as an independent workflow run

- The queue's Apply job is a short dispatcher. It calls the GitHub workflow_dispatch endpoint for gateway-inbox-apply.yml once per admitted request and exits after GitHub accepts or rejects each dispatch.
- The dispatch envelope preserves the exact admitted issue_number, request_id, request_digest, actor_id, target repository, idempotency_key, operation, queue_attempt, and pinned gateway_sha.
- The Apply workflow is dispatched on the protected default ref so GitHub can load its workflow definition; the child workflow checks out the exact gateway_sha captured during admission.
- The child Apply workflow remains responsible for re-fetching and authenticating the source Issue, revalidating the exact request digest and target, minting least-privilege tokens, executing the registered operation, and publishing the terminal result.
- Workflow-dispatch acceptance is not operation success. Only the child Apply workflow's terminal result comment and verified target state establish success.

### 3. Preserve per-target serialization and idempotency

- The child Apply workflow retains the concurrency group keyed by the exact target repository.
- The queue scan admits at most one request per target in a batch; the active dispatch lease prevents a subsequent scan from admitting another request for the same target before the child result or lease recovery.
- Request IDs, digests, idempotency keys, exact source-Issue validation, actor authentication, operation registry checks, and target policy are unchanged.
- A failed workflow-dispatch call is reported against its request ID. Its existing lease remains subject to the scheduled recovery path; the dispatcher does not mutate the target repository.

### 4. Release the serialized queue scan after dispatch acceptance

- The queue parent waits for the short Apply-dispatch job, not for the independent child Apply runs to finish.
- The continuation job dispatches the next serialized queue scan after discovery and child-dispatch acceptance. The next scan may admit other target repositories while earlier child workflows execute.
- The target-lifecycle observer is dispatched from the short continuation job. It is not a separate job in the serialized queue workflow and cannot hold the queue concurrency group while it runs.
- The five-minute scheduled scan and documented recovery modes remain the recovery path for coalesced dispatches, runner delays, and expired leases.

## Security and failure behavior

- The dispatcher job has only Contents: read and Actions: write on the Gateway repository. It does not mint a target App token, write target contents, or execute a registered operation.
- Child Apply jobs retain their existing least-privilege permissions, exact pinned Gateway SHA, target visibility checks, source actor verification, and target-scoped concurrency.
- If a child workflow is queued or slow, the queue parent still completes after dispatch acceptance and releases the serialized queue scan.
- If GitHub rejects a dispatch, the dispatcher records the request ID and fails the dispatch job; the continuation still runs, and the durable lease/recovery process handles the unstarted request.
- If a child workflow fails or expires, its own result and lease-recovery path remain authoritative. No request is marked successful merely because workflow dispatch returned HTTP success.
- The owner/scheduled unadmitted-request recovery script is directly executable and bootstraps the repository root before importing Gateway modules. Its optional `continue-on-error` result is written to the workflow summary so a skipped recovery scan is visible while stale-run recovery and queue reconciliation continue.
- The unadmitted-request scan uses a bounded 25-result, metadata-only GraphQL search and excludes Issues that already carry queue/preview/inbox/result lifecycle comments or final labels. It fetches each candidate Issue body individually and reads comments in bounded 25-item pages (up to 100); a truncated comment inventory prevents dispatch and marks the overall scan incomplete. Active Preview-run inventory is queried separately for queued and in-progress runs and fails closed if either bounded result is incomplete. The shared 1 MB queue API response guard is unchanged; the workflow summary records scanned count, matching total, metadata page size, whether another page exists, comment-inventory completeness, and overall scan completeness.

## Consequences

- A queued child Apply or target observer no longer blocks admission of unrelated repositories.
- The queue can continue processing up to five distinct target repositories per scan while earlier child workflows execute.
- Per-target operations remain serialized by the child workflow's concurrency group and the durable admission lease.
- The queue workflow run becomes a short-lived coordinator; child Apply workflows become independently observable executions.
- ADR-0003 remains authoritative for FIFO ordering, batch size, and target uniqueness; this ADR supersedes its reusable-matrix execution and batch-completion continuation details.

## Validation

- Unit tests cover exact dispatch-envelope preservation, invalid digest/SHA rejection, one child workflow dispatch per admitted request, and partial dispatch failure.
- Workflow-contract tests assert that the queue uses asynchronous child dispatch, carries the admitted attempt and Gateway SHA, and dispatches the lifecycle observer from the continuation job.
- Integration validation must confirm that a queued child Apply does not prevent the next queue scan from starting, while a second request for the same target remains unadmitted until the first lease is terminal or recovered.
- Direct-execution regression tests run the unadmitted-request recovery script with `PYTHONPATH` unset and confirm that it reaches normal token/repository validation rather than failing to import the `scripts` package.
