# ADR-0008: Event-driven reconciliation for Gateway queue records

- Status: Accepted
- Date: 2026-12-12
- Owners: Gateway maintainers
- Related: [ADR-0002](ADR-0002-request-lifecycle-reconciliation.md), [ADR-0003](ADR-0003-bounded-sequential-queue-batches.md), [ADR-0005](ADR-0005-queue-observability-and-manual-review.md), [ADR-0007](ADR-0007-app-api-capacity-efficiency.md), [Issue #3067](https://github.com/mojtaba-arvin/github-agent-gateway/issues/3067)

## Supersession

[ADR-0009](ADR-0009-gateway-delivery-finalization-boundary.md) supersedes the open manual-review Issue/label/assignee model for new requests. This workflow remains a bounded migration and diagnostic path for legacy open records only. New unresolved outcomes are finalized as closed `gateway-result-unconfirmed` receipts; later agent investigation is explicit and never reopens the Gateway request.

## Context

The durable queue scan inspects active `gateway-request` records every five minutes. Manual-review records are reconciled by a separate workflow. A live scan before the current batching work processed 143 indexed Issues and fetched 102 comment pages:
- 52 active-queue Issues: 52 comment pages, 15,533 ms;
- 50 manual-review Issues: 50 comment pages, 15,207 ms;
- total: 118 API calls, 39,053 ms, 11 Actions-run lookups, and zero rate-limit responses.

A terminal result comment identifies the exact source Issue. However, comments created with the repository's `GITHUB_TOKEN` do not trigger another workflow run. Listening to `issue_comment.created` while continuing to publish results with `GITHUB_TOKEN` therefore does not provide an event-driven path. The Gateway Apply workflow already mints a Gateway-repository GitHub App token with the minimum control-plane permissions needed to publish trusted result comments.

A second lifecycle gap was found during live acceptance: closing a source Issue in the Apply workflow before the result marker had been reconciled could leave a closed Issue indexed by `gateway-request` but excluded from the five-minute open-queue scan. Event runs can also be replaced while pending because GitHub Actions concurrency retains only the newest pending run in a group.

## Decision

### 1. Separate active admission from reconciliation

- The frequent durable Apply queue scanner reads only Issues indexed by `gateway-request` that are open.
- Manual-review Issues remain excluded from Apply admission.
- Result-event reconciliation fetches one exact source Issue and never enumerates the queue.
- Existing queue comments remain the durable authoritative state. Labels are discovery indexes only.

### 2. Use GitHub-native App-authored result events

- A dedicated workflow listens to `issue_comment.created`.
- Successful and post-executor failure result comments are published with the Gateway-repository App token, not `GITHUB_TOKEN`. This causes GitHub to deliver the comment event.
- The trusted event author is exactly `mojtaba-repository-automation[bot]`; the comment body must start with `gateway-result:v1`.
- Legacy `github-actions[bot]` result comments remain accepted by scheduled/manual reconciliation for compatibility, but are not relied upon to trigger the event workflow.
- The Gateway App token is scoped to the Gateway repository and uses the existing `issues:write` permission already required for Inbox control-plane operations. Target-repository tokens are not used to publish Gateway result comments.
- The event workflow fetches the exact source Issue and accepts it only when it is a valid Gateway request with an active `gateway-request` label, or a legacy open `gateway-manual-review` label during migration.
- The queue processor reads comments for that one Issue, then applies the same trusted queue-marker, requester identity, request envelope and digest, request ID, terminal-result, and exact workflow-run correlation checks used by scheduled reconciliation.
- A targeted event may reconcile a verified terminal result, extend a verifiably active lease, or finalize an ambiguous Gateway outcome as a closed unconfirmed receipt. It cannot admit or dispatch Apply.
- The event is a wake-up signal only, not proof of a terminal result or authorization for Apply.

### 3. Close after the Gateway operation is terminal

- The Apply workflow publishes the terminal result but does not close the source Issue or remove its `gateway-request` label.
- The exact result reconciler updates the durable queue marker first. After a verified `ok`, `dispatched` (exact run correlation), or deterministic cancellable/rejected terminal result is durably published/reconciled, it applies the shared `close_reason_for_result` lifecycle policy and closes the Gateway request Issue.
- A `dispatched` result closes the Gateway request Issue even while the target run is queued/in progress or if it later fails/cancels. Target execution, target PR/Issue state, tests, and product acceptance are outside Gateway Issue lifecycle.
- Technical failures, `partial`, ambiguous, and uncorrelated outcomes are finalized as closed unconfirmed receipts; no new open manual-review task is created.
- The five-minute open-queue scan can therefore recover a missed or cancelled result event: the source Issue remains open and indexed until reconciliation completes.
- A separate `terminal_recovery` scan reads only closed Issues still carrying `gateway-request`. It reconciles terminal results or moves ambiguous records to manual review, and it never admits or dispatches Apply. This recovers legacy records closed by earlier Apply workflow versions.
- The `terminal_recovery` scan runs every 30 minutes alongside the existing manual-review sweep.

### 4. Retain periodic durable recovery

- The active queue scan continues every five minutes. It recovers missed result events and remains the only scheduled path that admits queued requests for Apply.
- A scheduled terminal-recovery scan runs every 30 minutes over closed `gateway-request` records; it is read-only with respect to target repositories and cannot dispatch Apply.
- The scheduled manual-review sweep is retained only as a bounded migration path for legacy open records. New unresolved outcomes are finalized and closed; they are not added to an open manual-review index.
- The protected workflow also exposes `workflow_dispatch` with a required Gateway-injected `gateway_request_id`; an authorized `workflow.dispatch` request can run terminal recovery and the full manual-review sweep immediately.
- Scheduled and operator-dispatched manual-review paths clear issue-specific filters. The event path alone uses the exact Issue number.
- No public Webhook receiver, external server, PAT, MCP, or consumer-repository secret is introduced.

### 5. Serialize queue-state writers

- Queue discovery and event-driven result reconciliation share the same non-cancelling GitHub Actions concurrency group.
- This prevents the queue scan and result-event workflow from concurrently overwriting the same queue marker or label state.
- GitHub Actions may replace an older pending run when a newer run enters the same concurrency group. The open-queue scan, terminal-recovery scan, and manual-review sweep are the durable recovery paths.
- The active queue retains its FIFO ordering, batch limit, one-request-per-target-per-batch rule, and per-target Apply serialization.
- Conflicting terminal results, missing workflow-run correlation, malformed markers, changed request bodies, or incomplete pagination fail closed.
- Ambiguous writes are never automatically replayed.

### 6. Keep telemetry failure domains separate

- Active queue scan metrics report active admission reads.
- Targeted event metrics report one exact Issue, its comment pages, Actions lookups, elapsed time, API errors, and rate-limit responses.
- Terminal-recovery and manual-review sweep metrics remain separate.
- Do not combine Gateway-local `GITHUB_TOKEN` metrics with target App installation metrics from ADR-0007.

## Consequences

- A Gateway App-authored result comment can wake reconciliation for one exact Issue; a `GITHUB_TOKEN` comment cannot be relied on to trigger another workflow.
- The source Issue remains open and indexed until the result marker is reconciled, allowing the five-minute scan to recover a missed event.
- The 30-minute terminal-recovery scan cleans up legacy closed request records without opening Apply admission.
- Targeted reconciliation cannot dispatch Apply; the scheduled active queue remains the only admission path.
- Shared concurrency prevents simultaneous queue-marker writes across the scheduled and event workflows; newer pending events may replace older pending events, so the scheduled scans remain authoritative recovery.
- A bounded legacy sweep drains historical open records. New ambiguous records are closed receipts and are not part of an automatic human-review queue.
- The expected reduction is proportional to the number of terminal records removed from the active index before the next five-minute scan; the live baseline suggests removing approximately 50 comment-page reads and 15 seconds from each frequent scan when the 50-record manual-review population is excluded, subject to post-change measurement.
