# ADR-0003: Bounded target-isolated queue batches and execution observability

- Status: Accepted
- Date: 2026-12-11
- Owners: Gateway maintainers
- Related: [ADR-0001](ADR-0001-gateway-control-plane-quota-isolation.md), [ADR-0002](ADR-0002-request-lifecycle-reconciliation.md), [Issue #2506](https://github.com/mojtaba-arvin/github-agent-gateway/issues/2506)

> **Partial supersession (2026-12-16):** The durable FIFO, five-request batch bound, one-request-per-target admission, and target-scoped concurrency remain in force. The reusable Apply matrix and 'next scan only after batch completion' execution/continuation rules below are superseded by [ADR-0006: Asynchronous Apply dispatch and short queue-drain critical sections](ADR-0006-asynchronous-apply-dispatch.md). The queue run now waits only for child workflow-dispatch acceptance, not child execution or lifecycle-observer completion.

## Context

The durable Issue Inbox is the source of truth for pending requests. Before this decision, each drain admitted a bounded batch but executed its Apply jobs serially, even when requests targeted independent repositories. Under sustained request volume, serial execution created avoidable head-of-line blocking and low throughput. The queue also needs operational measurements to distinguish a slow drain from lost or ineligible work.

Unbounded concurrency is not acceptable: requests can mutate the same target repository, and the existing lease/result/idempotency boundaries must remain authoritative. Bounded parallelism is safe only when a batch contains at most one request per target repository and the reusable Apply workflow independently serializes all requests for the same target. This also avoids GitHub Actions concurrency-group pending-run replacement for duplicate target groups.

## Decisions

### 1. Keep Issues as the durable FIFO queue

- Workflow-authored queue markers on Gateway Issues remain the source of truth.
- The gateway-request label remains a discovery index only.
- Requests are considered in creation order; malformed, unauthorized, non-due, or ambiguous records are skipped or sent to manual review under ADR-0002.
- GitHub Actions dispatches are wake-up hints, not durable queue entries.
- The five-minute scheduled scan remains the recovery path for coalesced or cancelled pending dispatches.

### 2. Admit a bounded batch of five

- Each queue scan may lease at most five eligible requests.
- The bound is deliberately small to limit matrix size, output size, and the blast radius of a single drain.
- A scan selects at most one request per target repository. If an earlier eligible request for a repository is already selected, later requests for that same repository remain queued for the next drain; the scanner continues looking for eligible requests targeting other repositories.
- The next scan is dispatched only after the current batch has completed or failed, preserving a single serialized drain chain.

### 3. Parallelize only across distinct target repositories

- The reusable Apply workflow matrix uses `max-parallel: 5`.
- The Apply workflow concurrency group is keyed by the exact target repository, so independent repositories may execute concurrently while all requests for the same repository remain serialized across queue and manual dispatch paths.
- The queue scanner admits at most one request per target repository in a batch. This is required because GitHub Actions concurrency groups retain only one pending run; duplicate target groups in one matrix could otherwise replace a pending request.
- A later eligible request for a target already represented in the batch is deferred, not discarded; the next drain rediscovers it from its durable Issue marker.
- `fail-fast: false` ensures one failed request does not cancel other independent target requests in the same batch.
- Per-request idempotency, exact source Issue validation, least-privilege token minting, and target operation policy remain unchanged.

### 4. Use one target-scoped lease per parallel Apply

Each Apply job has a 20-minute timeout. Because a batch contains at most one request per target repository and distinct targets execute concurrently, every selected request receives the same lease:

`lease_minutes = 25 + 15 = 40`

The 25-minute slot includes the 20-minute Apply timeout plus five minutes of scheduling margin; the additional 15 minutes is a recovery margin. Leases remain bound to the exact parent queue workflow run. Expired leases still follow ADR-0002: reconcile trusted terminal evidence first, extend only for a verified active queue run, otherwise fail closed to manual_review. No batch behavior authorizes blind replay.

### 5. Emit sanitized queue telemetry

Every drain summary reports:
- number of labeled Issues scanned;
- number of requests selected and the configured batch bound;
- oldest selected request age in seconds;
- per-Issue admission decision and its lease duration.

Telemetry must not include request bodies, secrets, installation tokens, or unredacted API response payloads. These measurements provide an initial throughput and wait-time baseline without adding a separate database or hosted service.

### 6. Optimize reads only against measured evidence

The initial batch implementation retains the current exact Issue and comment verification path. API-read optimization is a follow-up: measure calls and elapsed time first, then introduce bounded caching or grouped reads only where the result preserves current actor, digest, request ID, workflow-run, and result-author checks. A stale cache must never authorize Apply or reconcile a terminal result.

### 7. Track asynchronous target execution separately

A Gateway dispatched result means only that the target workflow was accepted for dispatch. It does not mean that target execution succeeded. The target workflow lifecycle is a separate follow-up: persist its exact repository, workflow run ID/URL, and terminal conclusion, then expose target_running, target_succeeded, or target_failed independently from Gateway queue completion. Never automatically redispatch a target workflow because its outcome is delayed or ambiguous.

### 8. Manual review remains an explicit operational state

- Every manual_review record retains its reason and exact queue-run evidence.
- A later verified terminal result may reconcile the record, but it does not authorize replay.
- A dedicated report and operator recovery procedure are follow-up work; unresolved records must not be silently deleted or automatically retried.

## Target architecture

```text
Issue Inbox (durable FIFO)
        |
        v
Queue Scanner + Admission Control
  - actor / digest / visibility checks
  - bounded batch <= 5
  - 40-minute leases bound to the exact parent queue run
        |
        v
Target-isolated Apply Matrix (max-parallel = 5)
        |
        +------> Gateway terminal result reconciliation
        |
        +------> Target workflow correlation (separate lifecycle)
        |
        v
Completed / Failed / Manual Review
        |
        v
Sanitized wait-time and drain telemetry
```

## Acceptance criteria

- Batch size never exceeds five.
- No batch contains duplicate target repositories; different targets may execute concurrently and same-target requests remain serialized.
- Every lease covers one target-scoped Apply timeout plus scheduling and recovery margins.
- Existing digest, actor, target, result-author, exact workflow-run, and no-blind-replay checks remain intact.
- Queue summaries expose scanned/selected counts and oldest selected wait without sensitive payloads.
- Tests cover batch bounds, unique target selection, cross-target parallelism, same-target serialization, lease calculations, telemetry, and existing lifecycle recovery behavior.
- Required CI and policy checks pass; live post-merge observation confirms multiple eligible requests can be admitted and reconciled safely.

## Deferred work

- Target workflow terminal-state correlation and dashboard.
- API read optimization based on measured request counts and elapsed time.
- Manual-review queue/report and controlled recovery workflow.
- Load/recovery tests at realistic sustained queue volume.

These are separately reviewable changes and must not weaken the initial queue safety boundary.

## Terminal target completion wake-up

When the target lifecycle observer verifies a newly terminal target workflow result, it dispatches one additional durable Apply queue scan. The queue workflow's existing concurrency group serializes this wake-up with scheduled and other event-driven scans. The observer emits no wake-up for an already-terminal marker, preventing a queue/observer dispatch loop. This shortens the gap between a target operation finishing and the next request for that same target becoming eligible without permitting overlapping target mutations.
