# ADR-0002: Reconcile Gateway request lifecycle with terminal execution evidence

- Status: Accepted
- Date: 2026-12-11
- Owners: Gateway maintainers
- Related: [ADR-0001](ADR-0001-gateway-control-plane-quota-isolation.md), [Issue #2459](https://github.com/mojtaba-arvin/github-agent-gateway/issues/2459)

## Supersession

[ADR-0009](ADR-0009-gateway-delivery-finalization-boundary.md) supersedes this ADR wherever it describes unresolved outcomes as open Issues, operator-owned manual-review queues, or due-dated follow-up tasks. `manual_review` remains an internal queue/evidence classification only; the source Issue is finalized as a closed `gateway-result-unconfirmed` receipt.

## Context

The durable queue writes a `dispatching` lease before invoking the reusable Apply workflow. Apply publishes a sanitized `gateway-result:v1` comment and may close the source Issue. The queue marker is a separate comment and was not transitioned when Apply published its result.

This created two observable inconsistencies:

1. A successful or failed Apply could leave the queue marker at `dispatching`.
2. The scanner queried only open Issues, while Apply closes terminal requests. A closed Issue therefore disappeared from the queue discovery scan before its queue marker could be reconciled.
3. When a lease expired, the scanner moved directly to `manual_review` without first looking for a matching terminal result or verifying the exact queue workflow run.

The result was an audit record whose queue state could disagree with the actual Apply result. A timeout must not be interpreted as proof that an operation did not happen.

## Decisions

### 1. Treat the Issue as the durable record and the label as an index

- Only `github-actions[bot]`-authored `gateway-queue:v1` comments are eligible as queue state; human-authored lookalikes are ignored.
- The latest valid workflow-authored `gateway-queue:v1` comment is the authoritative queue state.
- The `gateway-request` label is only a discovery index; it is not proof of acceptance or execution.
- Scan both open and closed labeled Issues. Terminal Apply results can close their source Issue before the next queue scan.
- Keep the scan bounded and paginated. Remove the admission label after a terminal result is reconciled to `completed` or `failed`. Legacy `manual_review` records are migrated to closed unconfirmed receipts; new requests never use an open manual-review label.

### 2. Reconcile terminal results before evaluating leases or retry eligibility

For each labeled request, the scanner must first:
1. Re-fetch the Issue and verify its authenticated author ID.
2. Parse the exact request envelope and recompute its body digest.
3. Require the request ID, digest, and target repository to match the latest queue record.
4. Inspect only `github-actions[bot]`-authored result comments on that same Issue, match the exact request ID, and require the Workflow run URL to resolve to the exact Gateway queue workflow in the same repository.
5. Persist the terminal queue state and result/run references before removing the admission label; preserve unresolved evidence in a closed `gateway-result-unconfirmed` receipt.

A result comment on another Issue, a different request ID, or a request whose body no longer matches the queued digest is never evidence for this queue record.

### 3. Define terminal queue-state mapping

| Apply result header | Queue state | Automatic retry |
|---|---|---|
| `ok` | `completed` | Never |
| `error` / `failed` with an authenticated GH-021 Preview result proving `template_update_mode=preview`, `no_writes=true`, and `writes_performed=false`, with `adoption_status=BLOCKED` or a non-retryable `TEMPLATE_UPDATE_PREVIEW_FAILED` | `failed` queue outcome; close only the request tracker as `completed` after result publication | Never |
| Other `error` or `failed` | `failed` | Never |
| `dispatched` | `completed` and close the Gateway request Issue after result publication/reconciliation | Never; target execution has a separate lifecycle and is not part of Gateway completion |
| `dispatched_unmatched` or `already_dispatched` | `failed` / closed `not_planned` with `gateway-result-unconfirmed` | Never; exact target run correlation is missing or ambiguous |
| `partial` | `failed` / closed `not_planned` with `gateway-result-unconfirmed` | Never |
| Conflicting terminal result comments | `failed` / closed `not_planned` with `gateway-result-unconfirmed` | Never |

The queue records the Apply status, result comment ID/URL, workflow run URL, and publication timestamp. A terminal result is not rewritten into success merely because the enclosing GitHub Actions run completed successfully. A `dispatched` result means only that a target run was accepted and uniquely correlated. That exact correlation completes Gateway delivery and closes the Gateway request Issue; it makes no claim about target workflow success. Target run status/conclusion, target PR/Issue state, tests, and product acceptance never delay or reopen the Gateway request Issue.

### 4. Bind every dispatch lease to its exact queue workflow run

When the scanner changes a record to `dispatching`, it persists the current queue workflow run ID and URL alongside the lease deadline. The queue job receives only `Actions: read` for inspecting that run; it does not gain target-repository authority.

When a lease expires:
- First reconcile a matching terminal result, regardless of the previous lease status.
- If no result exists and the exact queue run is explicitly still queued/in progress, extend the lease by a bounded interval. Do not start another Apply.
- If the run is completed, missing, inaccessible, or cannot be proven to be the exact Gateway queue workflow in this repository, record an internal `manual_review` queue state, publish the unresolved evidence, and close the source Issue as `not_planned` with `gateway-result-unconfirmed`.
- Never automatically replay an ambiguous or expired Apply. Manual review requires inspection of the exact run and target resource before a new request is considered.

### 5. Preserve the retry safety boundary

- Only an explicitly classified rate-limit rejection that occurred before any successful write may enter automatic retry.
- Permission failures, ordinary 403/404 responses, 5xx/transport ambiguity, post-write failures, and partial outcomes are not automatic retries.
- Retry eligibility remains bounded to six Apply attempts.
- For automatic Apply attempts, the request ID, body digest, actor ID, target repository, operation, and idempotency key remain immutable. The explicit release-retry exception is a distinct new request with a new request ID/digest, while preserving the actor, target, operation, and semantic idempotency key.
- Queue recovery never broadens App permissions, changes target policy, or uses a PAT/consumer secret.
- A narrowly registered read-only verifier may authorize one explicit `rest.releases.publish_from_workflow` follow-up only after proving the exact immutable annotated tag, one terminal failed-or-cancelled tag-push run, no usable distribution artifact, and no release/draft. This is not an automatic queue retry: the new request must carry `retry_of_issue_number` and the same semantic idempotency key, claim admission must reuse the predecessor tombstone, and execution may ignore only that exact failed run. An exact already-published release with complete uploaded assets is resolved as completed, while drafts and partial inventories remain unresolved. All other ambiguous or partial outcomes remain non-replayable; see [Gateway reconciliation](../reconciliation.md).

### 6. Keep state transitions idempotent and observable

- Reconciliation is safe to run repeatedly. Re-reading the same result cannot create another Apply.
- Conflicting result statuses fail closed to the internal `manual_review` state and are recorded on a closed `gateway-result-unconfirmed` receipt.
- Queue decisions log only sanitized Issue numbers, state transitions, and result/run references; no request payloads or credentials.
- A queue marker remains the audit record even after its discovery label is removed. `gateway-result-unconfirmed` remains on the closed source Issue as a searchable audit classification; it does not schedule or authorize work.
- If the control-plane API cannot persist a marker transition or remove a label, the workflow reports the failure and leaves the record recoverable on a later scan.

## State model

```text
validated request
      |
      v
    queued ---- explicit safe rate-limit rejection ----> queued (retry_at, attempt <= 6)
      |
      v
  dispatching ---- matching terminal result ----------> completed / failed
      |                         |                       / manual_review
      |                         +-- partial/conflict --+
      |
      +---- expired lease + exact run active ----------> dispatching (lease extended)
      |
      +---- expired lease + no verifiable result ------> manual_review
```

Legacy `manual_review` records may be diagnosed once during migration. After the diagnostic result is recorded, the source Issue is closed and is never automatically re-dispatched.

## Acceptance and verification

The queue test suite must cover:
- success and failure result reconciliation;
- request ID mismatch and conflicting result comments;
- partial outcomes;
- closed-Issue discovery;
- active-run lease extension and completed/unavailable-run manual review;
- no replay when a result or ambiguous expired lease exists;
- idempotent repeated reconciliation, terminal label cleanup, and durable manual-review indexing.

The full repository test suite and required PR policy/CI checks remain mandatory. No direct push to `main`, force-push, protection bypass, or weakened check is permitted.


### 7. Consume Bootstrap Apply idempotency keys only at durable queue admission

A canonical Bootstrap Apply idempotency key identifies the exact logical operation (target repository, immutable Bootstrap source commit, destination base SHA, plan digest, and optional existing-PR context). The key is not consumed merely because it appears in an Issue body.

- A request rejected during Preview validation, or a Preview-ready request that never receives a durable queue-admission marker, has not been admitted and does not consume the key.
- Only `github-actions[bot]`-authored `gateway-queue:v1` or `gateway-result:v1` markers on the same source Issue are trusted as durable admission evidence. The replay guard re-fetches comments for every prior Issue whose parsed Apply request carries the same key and verifies the marker's exact `request_id` before rejecting the replay; human-authored lookalikes are ignored.
- A matching terminal `gateway-result:v1` record consumes the key even if a queue marker is unexpectedly absent, except for a trusted `Status: failed` result with `Error category: PRE_EXECUTION_FAILURE` and `Executor outcome: skipped`. That exact combination proves the registered executor did not start and releases the key. Legacy results without the explicit outcome field require a live lookup of the exact Gateway run and proof that the matching Apply job failed while the executor step was skipped; missing or ambiguous run evidence fails closed.
- Executor failures, post-execution publication failures, partial results, missing/malformed results, and ambiguous outcomes continue to consume the key. A failure after the executor started must never be mislabeled as pre-execution; the failure publisher emits `POST_EXECUTION_FAILURE` when the executor succeeded but a later step failed, and `EXECUTOR_FAILURE_UNCLASSIFIED` when the executor itself failed without structured diagnostics.
- A malformed admission marker, mismatched request ID, excessive candidate set, or inability to read a candidate Issue's comments fails closed to manual diagnosis. Issue open/closed state and Preview status alone are not admission evidence.
- Global request-ID uniqueness remains independent and stricter: a request ID already present in another Gateway request Issue is rejected even if that earlier request never reached queue admission.
- The full all-Issue request-ID and candidate-key scan remains at the Apply authorization boundary. This change does not replace it with a stale queue snapshot or GitHub Search. Per-target Apply serialization and durable queue admission remain the concurrency controls.

This distinction prevents a pre-queue validation rejection from permanently blocking a valid retry without weakening replay protection for queued, running, completed, failed, or ambiguous executions.
