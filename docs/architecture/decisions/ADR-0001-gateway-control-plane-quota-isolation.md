# ADR-0001: Separate Gateway control-plane quota from target execution quota

- Status: Accepted
- Date: 2026-12-11
- Owners: Gateway maintainers

## Context

Gateway's Issue Inbox uses one GitHub App installation for both Gateway-owned control-plane traffic (reading the source Issue, validating/queueing it, publishing its result, and maintaining retry leases) and target-repository execution. These are distinct trust and failure domains, but they consume the same installation API budget.

A live Apply run for Gateway Request #2294 showed the failure mode: the App installation received HTTP 403 (API rate limit exceeded) while the workflow re-fetched the source Issue. The subsequent attempt to publish a failure comment used the same exhausted installation quota and also failed. The Issue remained open without a terminal result or retry record.

The existing retry queue (#1708) handles explicitly classified rate limits emitted by the executor, but the workflow's source-Issue/control-plane preflight and result-publication steps are outside that executor boundary. Initial requests also used to invoke independent Apply runs, bypassing the serialized retry queue.

## Decision

### 1. Split control-plane and target-plane credentials

Use the repository-scoped Actions `GITHUB_TOKEN` for operations confined to the Gateway repository's own Issue Inbox:
- source Issue reads and comments;
- request queue labels and queue-marker comments;
- closing a request after a published terminal result;
- queue discovery, lease updates, and queue summaries;
- Gateway-local privacy redaction and cleanup dispatch.

Grant only the job-level permissions required for these operations (`issues: write`; `actions: write` only where a cleanup workflow must be dispatched).

Keep GitHub App installation tokens for target-repository operations and capability-specific execution. Never use the Gateway-local `GITHUB_TOKEN` as a target credential, never broaden target permissions, and never expose either token in logs or Issue content.

This creates separate rate-limit pools: a burst of target operations cannot consume the Gateway repository's control-plane budget needed to record and recover those requests.

### 2. Treat rate limiting as a lifecycle state, not a terminal failure

An explicitly identified 403/429 rate-limit rejection is retryable only when evidence proves no write succeeded. Preserve allowlisted rate-limit headers and a UTC retry time. Queue safe requests durably; send ambiguous transport failures, post-write failures, permission denials, and private/unverified targets to fail-closed/manual-review paths.

The control plane must remain able to publish queue/result state when the target App installation is rate-limited. If the Gateway-local Actions token itself is rate-limited, do not claim a durable queue write succeeded; retain the workflow run as diagnostic evidence and require bounded reconciliation rather than blind replay.

### 3. Use one durable admission queue for initial and retry execution

Preview first adds the `gateway-request` discovery label, then persists the initial `gateway-queue:v1` record to the source Issue, and finally dispatches the queue workflow as a wake-up hint. The worker scans only open Issues carrying that label, then validates the request envelope and marker. The label is a bounded discovery index; the Issue marker remains authoritative queue state. If label creation fails, no queue record is accepted or dispatched. If marker creation fails after labeling, the scanner finds no queue record and Apply is not dispatched. The scheduled scan remains the durable recovery path if the wake-up is coalesced or unavailable. The same worker processes initial admissions and rate-limit retries; it sorts eligible Issues oldest-first, leases one request per queue run, and the reusable Apply matrix is capped at `max-parallel: 1`. The Issue marker—not workflow-dispatch delivery—is the source of truth.

Do not use one global GitHub Actions concurrency group as a substitute for a queue: Actions concurrency permits only one pending run in a group and can replace a pending run. The durable queue must retain every accepted request and recover expired dispatch leases without blindly replaying ambiguous mutations. The preview workflow must enqueue and dispatch the queue worker; it must not call the reusable Apply workflow directly.

### 4. Respect reusable-workflow permission ceilings

GitHub does not allow a called reusable workflow to elevate permissions above those granted by the caller job. The historical direct Preview-to-Apply call therefore had to grant the union of the nested Apply jobs' requirements (`contents: read`, `issues: write`, and `actions: write`) at that job boundary; otherwise GitHub rejected the workflow before any nested job or executor could start.

The current design removes that direct call: Preview only persists a durable queue record, and the queue workflow invokes reusable Apply. The queue's `apply` job explicitly grants exactly `contents: read`, `issues: write`, and `actions: write`, matching the nested `execute` and `privacy-cleanup` jobs. Keep these permissions on the caller job, not at workflow scope. A regression test must guard this caller/callee permission contract and ensure Preview does not regress to a direct reusable Apply call.

### 5. Preserve privacy and idempotency invariants

- Public Gateway: reject and redact private, internal, or unverified targets before exposing their identifiers.
- Never retry after a mutation may have succeeded.
- Validate actor ID, request ID, exact body digest, target repository, operation, and idempotency key before dispatch.
- Keep queue records bounded and sanitized; never store tokens, private keys, raw API bodies, or request payloads in logs.
- Do not use PATs, external servers, MCP, consumer-repository secrets, or local execution runtimes.

## Consequences

- Gateway-local Issue and queue traffic no longer shares the target App installation's rate-limit budget.
- Workflow permissions become explicit and narrower by job purpose.
- The existing App-token-only control-plane policy must be interpreted with this separation: `GITHUB_TOKEN` is permitted only for Gateway-owned Issue/Actions bookkeeping, never for target operations.
- Initial and retry Apply admissions now share the durable serialized queue; Preview no longer calls reusable Apply directly.
- A rate limit on the Gateway-local Actions token remains a separate failure mode and must be reported honestly rather than silently treated as recovered.


## Implementation note (2026-12-19)

The Issue Inbox preview wake and scheduled queue scanner continue to use the Gateway-local Actions token for Gateway-owned queue state and dispatch. When an explicit primary or secondary rate-limit response occurs, the queue scripts now preserve the durable request state, emit only the allowlisted response headers and a UTC `retry_at` to the Workflow summary and outputs, and authorize no Apply dispatch from the incomplete scan. The preview wake makes a best-effort sanitized source-Issue annotation; the scheduled scanner remains the bounded recovery path. Permission-denied 403s, transport failures, and ambiguous 5xx responses remain fail-closed. This does not change App permissions or introduce PATs or consumer-repository secrets.
