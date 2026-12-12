# ADR-0008: Event-driven reconciliation for manual-review queue records

- Status: Accepted
- Date: 2026-12-12
- Owners: Gateway maintainers
- Related: [ADR-0002](ADR-0002-request-lifecycle-reconciliation.md), [ADR-0003](ADR-0003-bounded-sequential-queue-batches.md), [ADR-0005](ADR-0005-queue-observability-and-manual-review.md), [ADR-0007](ADR-0007-app-api-capacity-efficiency.md), [Issue #3067](https://github.com/mojtaba-arvin/github-agent-gateway/issues/3067)

## Context

The durable queue scan currently inspects both active `gateway-request` records and `gateway-manual-review` records on every queue drain. A live scan after state-level instrumentation processed 143 indexed Issues and fetched 102 comment pages:
- 52 active-queue Issues: 52 comment pages, 15,533 ms;
- 50 manual-review Issues: 50 comment pages, 15,207 ms;
- total: 118 API calls, 39,053 ms, 11 Actions-run lookups, and zero rate-limit responses.

This traffic uses the Gateway-local `GITHUB_TOKEN`, not the target GitHub App installation budget. Manual-review records are not eligible for Apply, so reading all of their comments during every five-minute queue admission scan adds latency without increasing Apply throughput.

## Decision

### 1. Separate active admission from manual-review reconciliation

- The frequent durable Apply queue scanner reads only Issues indexed by `gateway-request`.
- Manual-review Issues remain excluded from Apply admission.
- Manual-review comments and result evidence are reconciled by a separate workflow; they are not read during every active queue scan.
- Existing queue comments remain the durable authoritative state. Labels are discovery indexes only.

### 2. Use GitHub-native event-driven wake-ups

- A dedicated workflow listens to `issue_comment.created`.
- It runs the targeted reconciliation path only when the comment author is exactly `github-actions[bot]` and the comment body starts with `gateway-result:v1`.
- The workflow fetches the exact source Issue and verifies the manual-review label, requester identity, request envelope and digest, bot-authored queue marker, request ID, result marker, and exact correlated workflow run before changing any state.
- The event is only a wake-up signal. It is not proof of a terminal result and cannot authorize Apply.
- No public Webhook receiver, external server, PAT, MCP, or consumer-repository secret is introduced.

### 3. Retain a periodic durable fallback

- A scheduled manual-review sweep runs every 30 minutes and reconciles the complete `gateway-manual-review` index.
- The protected workflow also exposes `workflow_dispatch` with a required Gateway-injected `gateway_request_id`; an authorized `workflow.dispatch` request can run the same full sweep immediately when an operator needs recovery before the next schedule.
- Both the scheduled and operator-dispatched paths clear any issue-specific filter and reconcile the complete manual-review index.
- The scheduled sweep remains read-only with respect to target repositories; it may update Gateway-local queue marker comments and labels only after the same exact validation as the event path.

### 4. Serialize reconciliation and preserve recovery semantics

- Event-triggered and scheduled manual-review reconciliation share one non-cancelling concurrency group.
- The active queue retains its existing FIFO ordering, batch limit, one-request-per-target-per-batch rule, and per-target serialization.
- A manual-review record with an unexpected non-manual state is withheld from admission and surfaced for review.
- Conflicting terminal results, missing workflow-run correlation, malformed markers, changed request bodies, or incomplete pagination fail closed.
- Ambiguous writes are never automatically replayed.

### 5. Keep telemetry failure domains separate

- Active queue scan metrics continue to report only active admission reads.
- Manual-review reconciliation reports its own Issue/comment pages, Actions lookups, elapsed time, API errors, and rate-limit responses.
- Do not combine Gateway-local `GITHUB_TOKEN` metrics with target App installation metrics from ADR-0007.

## Consequences

- Frequent queue drains no longer fetch comments for the manual-review population.
- A trusted result comment can trigger prompt reconciliation for one exact Issue.
- A 30-minute sweep preserves recovery if an event is missed.
- Manual-review records remain durable and operator-visible without competing with active Apply admission.
- The expected reduction is proportional to the manual-review population; the live baseline suggests removing approximately 50 comment-page reads and 15 seconds from each frequent scan, subject to post-change measurement.
