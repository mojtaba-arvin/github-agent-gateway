# ADR-0008: Event-driven reconciliation for Gateway queue records

- Status: Accepted
- Date: 2026-12-12
- Owners: Gateway maintainers
- Related: [ADR-0002](ADR-0002-request-lifecycle-reconciliation.md), [ADR-0003](ADR-0003-bounded-sequential-queue-batches.md), [ADR-0005](ADR-0005-queue-observability-and-manual-review.md), [ADR-0007](ADR-0007-app-api-capacity-efficiency.md), [Issue #3067](https://github.com/mojtaba-arvin/github-agent-gateway/issues/3067)

## Context

The durable queue scan currently inspects active `gateway-request` records every five minutes. Manual-review records are reconciled by a separate workflow. A live scan before the current batching work processed 143 indexed Issues and fetched 102 comment pages:
- 52 active-queue Issues: 52 comment pages, 15,533 ms;
- 50 manual-review Issues: 50 comment pages, 15,207 ms;
- total: 118 API calls, 39,053 ms, 11 Actions-run lookups, and zero rate-limit responses.

A terminal result comment is already an event identifying the exact source Issue. Scanning every active record again to discover a result that has just been published adds avoidable latency. The event must remain a wake-up signal only; it cannot authorize Apply or replace the durable scheduled scan.

## Decision

### 1. Separate active admission from reconciliation

- The frequent durable Apply queue scanner reads only Issues indexed by `gateway-request`.
- Manual-review Issues remain excluded from Apply admission.
- Result-event reconciliation fetches one exact source Issue and never enumerates the queue.
- Existing queue comments remain the durable authoritative state. Labels are discovery indexes only.

### 2. Use GitHub-native targeted result events

- A dedicated workflow listens to `issue_comment.created`.
- It accepts a wake-up only when the author is exactly `github-actions[bot]` and the body starts with `gateway-result:v1`.
- The workflow fetches the exact source Issue and accepts it only when it is a valid Gateway request with either the active `gateway-request` label or the `gateway-manual-review` label.
- The queue processor reads comments for that one Issue, then applies the same trusted queue-marker, requester identity, request envelope and digest, request ID, terminal-result, and exact workflow-run correlation checks used by scheduled reconciliation.
- A targeted event may reconcile a verified terminal result, extend a verifiably active lease, or move an ambiguous dispatch to manual review. It cannot admit or dispatch a queued request.
- The event is not proof of a terminal result and cannot authorize Apply.
- No public Webhook receiver, external server, PAT, MCP, or consumer-repository secret is introduced.

### 3. Retain periodic durable recovery

- The active queue scan continues every five minutes. It recovers missed result events and remains the only scheduled path that admits queued requests for Apply.
- A scheduled manual-review sweep runs every 30 minutes and reconciles the complete `gateway-manual-review` index.
- The protected workflow also exposes `workflow_dispatch` with a required Gateway-injected `gateway_request_id`; an authorized `workflow.dispatch` request can run the full manual-review sweep immediately.
- Scheduled and operator-dispatched manual-review paths clear issue-specific filters. The event path alone uses the exact Issue number.
- Scheduled reconciliation is read-only with respect to target repositories; it may update Gateway-local queue marker comments and labels only after the same exact validation as the event path.

### 4. Serialize queue-state writers

- Queue discovery and event-driven result reconciliation share the same non-cancelling GitHub Actions concurrency group.
- This prevents the queue scan and result-event workflow from concurrently overwriting the same queue marker or label state.
- If a newer event replaces a pending event in GitHub Actions concurrency, the five-minute active scan and 30-minute manual-review sweep remain the recovery paths.
- The active queue retains its FIFO ordering, batch limit, one-request-per-target-per-batch rule, and per-target Apply serialization.
- Conflicting terminal results, missing workflow-run correlation, malformed markers, changed request bodies, or incomplete pagination fail closed.
- Ambiguous writes are never automatically replayed.

### 5. Keep telemetry failure domains separate

- Active queue scan metrics report active admission reads.
- Targeted event metrics report one exact Issue, its comment pages, Actions lookups, elapsed time, API errors, and rate-limit responses.
- Manual-review sweep metrics remain separate.
- Do not combine Gateway-local `GITHUB_TOKEN` metrics with target App installation metrics from ADR-0007.

## Consequences

- A trusted result comment can reconcile one exact Issue without enumerating the active queue.
- Targeted reconciliation cannot dispatch Apply; the scheduled active queue remains the recovery and admission path.
- Shared concurrency prevents simultaneous queue-marker writes across the scheduled and event workflows.
- A 30-minute sweep preserves recovery for manual-review records if an event is missed.
- The expected reduction is proportional to the number of terminal records removed from the active index before the next five-minute scan; the live baseline suggests removing approximately 50 comment-page reads and 15 seconds from each frequent scan when the 50-record manual-review population is excluded, subject to post-change measurement.
