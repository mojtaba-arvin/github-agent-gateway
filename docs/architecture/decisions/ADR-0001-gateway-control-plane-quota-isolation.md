# ADR-0001: Separate Gateway control-plane quota from target execution quota

- Status: Accepted
- Date: 2026-12-11
- Owners: Gateway maintainers

## Context

Gateway's Issue Inbox uses one GitHub App installation for both Gateway-owned control-plane traffic (reading the source Issue, validating/queueing it, publishing its result, and maintaining retry leases) and target-repository execution. These are distinct trust and failure domains, but they consume the same installation API budget.

A live Apply run for Gateway Request #2294 showed the failure mode: the App installation received HTTP 403 (API rate limit exceeded) while the workflow re-fetched the source Issue. The subsequent attempt to publish a failure comment used the same exhausted installation quota and also failed. The Issue remained open without a terminal result or retry record.

The existing retry queue (#1708) handles explicitly classified rate limits emitted by the executor, but the workflow's source-Issue/control-plane preflight and result-publication steps are outside that executor boundary. The current queue scanner is serialized for retries, while initial requests still invoke independent Apply runs.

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

Do not use one global GitHub Actions concurrency group as a substitute for a queue: Actions concurrency permits only one pending run in a group and can replace a pending run. The durable queue must retain every accepted request and recover expired dispatch leases without blindly replaying ambiguous mutations.

### 4. Preserve privacy and idempotency invariants

- Public Gateway: reject and redact private, internal, or unverified targets before exposing their identifiers.
- Never retry after a mutation may have succeeded.
- Validate actor ID, request ID, exact body digest, target repository, operation, and idempotency key before dispatch.
- Keep queue records bounded and sanitized; never store tokens, private keys, raw API bodies, or request payloads in logs.
- Do not use PATs, external servers, MCP, consumer-repository secrets, or local execution runtimes.

## Consequences

- Gateway-local Issue and queue traffic no longer shares the target App installation's rate-limit budget.
- Workflow permissions become explicit and narrower by job purpose.
- The existing App-token-only control-plane policy must be interpreted with this separation: `GITHUB_TOKEN` is permitted only for Gateway-owned Issue/Actions bookkeeping, never for target operations.
- Initial Apply admission still requires a follow-up implementation; until that queue migration is complete, separate quotas reduce one failure coupling but do not by themselves serialize target operations.
- A rate limit on the Gateway-local Actions token remains a separate failure mode and must be reported honestly rather than silently treated as recovered.
