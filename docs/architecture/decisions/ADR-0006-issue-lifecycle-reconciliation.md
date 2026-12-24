# ADR-0006: Reconcile Gateway lifecycle tracker Issues without replay

- Status: Accepted
- Date: 2026-12-11
- Owners: Gateway maintainers
- Related: [ADR-0002](ADR-0002-request-lifecycle-reconciliation.md), [ADR-0003](ADR-0003-bounded-sequential-queue-batches.md), [ADR-0004](ADR-0004-target-workflow-lifecycle.md), [ADR-0005](ADR-0005-queue-observability-and-manual-review.md), [Issue #2509](https://github.com/mojtaba-arvin/github-agent-gateway/issues/2509)

## Supersession

[ADR-0009](ADR-0009-gateway-delivery-finalization-boundary.md) supersedes this ADR's open-Issue behavior for Gateway request receipts. Target-run observation may continue through labels and authenticated markers on a closed receipt; it must not keep the Gateway request Issue open or create an operator task for unavailable target work.

## Context

Gateway uses Issues for several different purposes: durable queue requests, asynchronous target-run tracking, manual-review records, and ordinary engineering backlog. GitHub's open-Issue list therefore is not a queue. A long-lived Issue may be an active request, a running target workflow, a failed execution awaiting remediation, a manual-review record, or ordinary planned work.

The queue and target observer already persist authenticated lifecycle markers, but terminal target-run markers could remain under the active `gateway-target-run` index and their tracker Issues could remain open indefinitely. This made historical executions look like work still waiting to run. The same age-only interpretation risks replaying operations whose dispatch or target execution already happened.

The reconciler must preserve the existing safety boundaries in ADR-0002 and ADR-0004. In particular, a terminal target failure is not a successful engineering task, and a stale or inaccessible run is never permission to dispatch again.

## Decisions

### 1. Issue age is an alert signal, never a state transition

Use elapsed age only to trigger observation and operator attention:

| Age since accepted queue marker / target marker | Action |
|---|---|
| Under 15 minutes | Normal observation window |
| 15–30 minutes | Advisory; verify the relevant scheduled drain/observer is progressing |
| 30–60 minutes | Operational alert; report the exact state and last trusted run reference |
| 60 minutes or more without a verifiable target outcome | Add `gateway-target-unavailable` to the closed receipt and remove it from the active target-run index |

Age alone must never classify a target as succeeded/failed or authorize a retry. The Gateway request receipt is already closed at the Gateway delivery boundary; age may only finalize the observer's active index as `gateway-target-unavailable`. No automatic replay is permitted for an aged, delayed, failed, cancelled, or unavailable record. If no target marker exists but an authenticated terminal queue marker proves the operation ended as `ok`, `error`, or `failed` without dispatch, remove the stale `gateway-target-run` label instead of creating a manual-review record.

### 2. Keep lifecycle indexes separate

- `gateway-request` indexes requests eligible for queue admission; it is not proof of queue acceptance.
- `gateway-target-run` indexes target executions that still require observation.
- `gateway-result-unconfirmed` classifies closed Gateway receipts whose delivery outcome could not be established.
- `gateway-target-unavailable` classifies closed receipts whose exact target run could not be observed within the bounded observation window.
- `gateway-manual-review` is legacy-only and is not created for new requests.
- `gateway-target-failed` and `gateway-target-cancelled` identify terminal outcomes on closed tracker Issues; any remediation is tracked in a separate engineering Issue.
- Ordinary Issues without a trusted Gateway lifecycle marker are not changed by the reconciler.

The Issue and its authenticated marker/comments remain the audit record. Labels are rebuildable discovery indexes, not authoritative state.

### 3. Apply terminal target tracker policy only after exact run verification

The observer must revalidate the exact source Issue, request digest, actor, target repository, Gateway-authored marker, workflow ID/path, run ID/URL, head SHA/ref, and workflow-dispatch event before a target state transition.

| Verified target state | Tracker Issue disposition | Automatic replay |
|---|---|---|
| `target_running` | Close the Gateway receipt as `completed`; retain `gateway-target-run` only as a read-only observer index | Never |
| `target_succeeded` | Close as `completed`; remove `gateway-target-run` | Never |
| `target_failed` | Add `gateway-target-failed`; close as `completed`; remove `gateway-target-run` | Never |
| `target_cancelled` | Add `gateway-target-cancelled`; close as `completed`; remove `gateway-target-run` | Never |
| `target_unavailable` for under 60 minutes | Close the Gateway receipt as `completed`; continue bounded observation through `gateway-target-run` | Never |
| `target_unavailable` for 60 minutes or more | Add `gateway-target-unavailable`; keep/close receipt as `completed`; remove `gateway-target-run` | Never |

Closing a successful tracker Issue means the observation task is complete; it does not rewrite or imply anything about a separate engineering backlog Issue. A failed/cancelled target tracker closes because its observation task has reached a verified terminal outcome; the outcome label remains as audit metadata. If remediation is warranted, it must be represented by a separate engineering Issue in the owning repository and must not be conflated with the closed Gateway request tracker.

### 4. Make reconciliation retryable and idempotent

- Terminal markers remain discoverable until their Issue state and labels are reconciled.
- Add the destination label before removing the active index label.
- For every verified terminal outcome, first add its outcome label when applicable, close the Issue as `completed`, then remove the active index label.
- If any API mutation fails, leave the active index in place so a later observer pass can retry cleanup.
- Terminal cleanup does not mint a target Actions token or re-read the target run; it revalidates the trusted Gateway marker and retries only the tracker mutation.
- Repeated reconciliation must converge to the same Issue state and labels without creating duplicate execution.

### 5. Preserve manual-review and backlog semantics

- Legacy manual-review records are migrated to closed audit receipts; no new target observer record remains open for manual review.
- A completed or failed queue result is reconciled according to ADR-0002; the queue label is removed only after the terminal marker/result is persisted.
- A dispatched result is not target success; target-run observation remains independent under ADR-0004.
- Ordinary open Issues are not bulk-closed, reprioritized, or relabeled because of age.
- Duplicate/superseded Issues may be closed only with explicit relationship evidence; completed Issues require verifiable completion evidence; otherwise they remain open for normal backlog triage.

### 6. Expose lifecycle state and evidence, not raw payloads

The observer summary reports Issue number, verified target state, tracker disposition, and canonical target run URL. It must not log request bodies, secrets, installation tokens, private target payloads, or unredacted API responses.

## Operational procedure

1. Reconcile queue requests from authenticated queue/result markers using ADR-0002.
2. Reconcile target runs from authenticated target markers using ADR-0004.
3. Remove terminal records from active discovery indexes only after the corresponding marker and Issue mutation succeed.
4. Close Gateway receipts at the delivery boundary. Preserve target outcomes as labels on the closed receipt; create or maintain separate target-side remediation Issues only when concrete corrective work is identified. Mark unavailable observations with `gateway-target-unavailable`, never an open manual-review task.
5. Triage ordinary backlog independently of Gateway execution state.

## Acceptance criteria

- Tests prove successful target trackers close only after exact terminal verification.
- Failed and cancelled target trackers close as `completed`, retain distinct outcome labels, and leave the active index; remediation is tracked separately.
- Target-unavailable records receive `gateway-target-unavailable` on the closed receipt after 60 minutes; no open manual-review task is created.
- A stale target-run label backed by a digest- and actor-matched terminal non-dispatch queue marker is removed without misclassifying the Issue as manual review.
- Terminal cleanup is rediscovered and retried after partial API failure.
- Terminal cleanup does not mint a target-repository token.
- Age alone never changes an Issue state or triggers replay.
- Existing queue actor, digest, run-correlation, least-privilege, and no-blind-replay tests remain green.
- Required CI and policy checks pass; all changes merge through a protected PR.
