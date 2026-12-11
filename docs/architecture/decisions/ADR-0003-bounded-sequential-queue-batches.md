# ADR-0003: Bounded sequential queue batches and execution observability

- Status: Accepted
- Date: 2026-12-11
- Owners: Gateway maintainers
- Related: [ADR-0001](ADR-0001-gateway-control-plane-quota-isolation.md), [ADR-0002](ADR-0002-request-lifecycle-reconciliation.md), [Issue #2506](https://github.com/mojtaba-arvin/github-agent-gateway/issues/2506)

## Context

The durable queue correctly admits one request per drain and serializes Apply. Under sustained request volume, one admission per Actions run creates avoidable orchestration overhead and low throughput. The queue also needs operational measurements to distinguish a slow drain from lost or ineligible work.

Increasing concurrency is not an acceptable shortcut: requests can mutate the same target repository, and the existing lease/result/idempotency boundaries must remain authoritative. A bounded batch must also account for the fact that its requests execute sequentially: assigning every record the same short lease at discovery time could cause later records to expire while waiting behind earlier Apply jobs.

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
- A scan stops after selecting five requests. It must not skip an earlier eligible request to fill the batch.
- The next scan is dispatched only after the current batch has completed or failed, preserving a single serialized drain chain.

### 3. Preserve sequential Apply

- The reusable Apply workflow matrix uses max-parallel: 1.
- fail-fast: false ensures one failed request does not cancel later independent requests in the same batch.
- Do not increase Apply parallelism as a throughput optimization without a separate concurrency-safety ADR and target-conflict model.
- Per-request idempotency, exact source Issue validation, least-privilege token minting, and target operation policy remain unchanged.

### 4. Stagger leases by sequential position

Each Apply job has a 20-minute timeout. A batch member's lease must cover the time spent waiting for earlier members, one full Apply execution slot, and a safety margin.

For zero-based batch position p:

`lease_minutes = (p + 1) * 25 + 15`

This produces leases of 40, 65, 90, 115, and 140 minutes for positions zero through four. The 25-minute slot includes the 20-minute Apply timeout plus five minutes of scheduling margin; the additional 15 minutes is a recovery margin. Leases remain bound to the exact parent queue workflow run. Expired leases still follow ADR-0002: reconcile trusted terminal evidence first, extend only for a verified active queue run, otherwise fail closed to manual_review. No batch behavior authorizes blind replay.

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
  - staggered exact-run leases
        |
        v
Sequential Apply Matrix (max-parallel = 1)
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
- Apply remains strictly sequential and a failure does not fail-fast cancel later requests.
- Lease durations are position-aware and cover the configured Apply timeout plus scheduling and recovery margins.
- Existing digest, actor, target, result-author, exact workflow-run, and no-blind-replay checks remain intact.
- Queue summaries expose scanned/selected counts and oldest selected wait without sensitive payloads.
- Tests cover batch bounds, sequential execution, lease calculations, telemetry, and existing lifecycle recovery behavior.
- Required CI and policy checks pass; live post-merge observation confirms multiple eligible requests can be admitted and reconciled safely.

## Deferred work

- Target workflow terminal-state correlation and dashboard.
- API read optimization based on measured request counts and elapsed time.
- Manual-review queue/report and controlled recovery workflow.
- Load/recovery tests at realistic sustained queue volume.

These are separately reviewable changes and must not weaken the initial queue safety boundary.
