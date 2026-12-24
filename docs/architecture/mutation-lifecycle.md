# Shared mutation lifecycle

## Scope

Every Gateway-owned mutating GitHub API request must be observable through a bounded, request-scoped evidence stream, regardless of whether it is issued by the core REST/GraphQL executor, the target-scoped App client injected into Bootstrap, the atomic-claim controller, the durable queue worker, the target-workflow observer, or the separate Projects v2 provisioner. A GraphQL query sent over HTTP POST is a read and is not classified as a mutation.

## Durable request preparation

Before the target executor is allowed to run, the Apply workflow acquires an immutable Git-tag claim. The claim commit binds the source Issue, run/attempt, request-ID digest, exact target repository, operation, request-body digest, and protected Gateway source SHA. Its lifecycle_state=prepared marker is the durable pre-mutation record. A claim is a tombstone: it is not released or silently replayed after an ambiguous outcome.

## Mutation evidence

The request-scoped evidence stream records bounded metadata only:

- operation sequence, client family, HTTP method, and bounded route;
- SHA-256 digest of the request body, never the body itself;
- HTTP status, elapsed time, and SHA-256 response digest;
- accepted, rejected, accepted-but-unreadable, GraphQL-error, or transport/upstream-ambiguous classification;
- retry safety only when the transport has proven the write was rejected before acceptance.

Core REST/GraphQL requests and Bootstrap App-backed REST/GraphQL requests share the same list through a context-local scope. The other Gateway API controllers use the same begin/finish/read-back helpers with explicit client-family labels; their terminal workflow outputs include an evidence count and digest. Read-back observations are correlated only to the exact mutation route or an explicitly declared related route, never to an unrelated latest write. GraphQL queries are excluded. The evidence limit is bounded; overflow is explicitly counted instead of silently disappearing.

The atomic claim controller verifies both the prepared commit object and the created tag ref before admitting execution. Ambiguous claim creation evidence is passed into the Apply failure publisher so an uncertain claim cannot be mistaken for a safe pre-execution failure. Queue and target-observer control-plane writes are also recorded; explicit verification reads are correlated to their corresponding mutation routes. The separate Projects v2 provisioner records GraphQL mutation evidence and exact query read-backs, including on failure.

## Reconciliation contract

An HTTP 2xx response proves transport acceptance, not necessarily operation completion. Release metadata updates also preserve the preflighted immutable `tag_name`, require the release `name` to remain bound to that tag, and re-read the peeled tag commit after the PATCH; a detached or retargeted draft is never reported as successful. Workflow dispatch and cancellation are asynchronous: an accepted dispatch without a unique correlated run, or a cancellation request whose run remains active after the bounded poll, is published as RESULT_UNCONFIRMED and quarantined with retry_authorized=false. Each operation adapter must still verify the resource it changed: exact ref absence after branch deletion, exact PR head/base after branch update, repository metadata after settings changes, PR auto-merge state after auto-merge updates, and terminal workflow state after cancellation/dispatch. A GraphQL mutation response containing errors is unconfirmed even if HTTP returned 2xx.

If delivery or read-back is ambiguous, do not replay a non-idempotent write. Keep the durable claim, publish RESULT_UNCONFIRMED with the exact request identity and mutation journal, classify the source Issue with gateway-result-unconfirmed, and close the Gateway receipt as not_planned after the evidence is durably published. Do not assign an owner, set a due date, or leave the Issue open for a future agent. A later explicitly requested agent investigation starts from the closed receipt and never reopens it. For workflow.run.cancel, the target observer may continue bounded read-only observation of the exact run after the Gateway receipt is closed; if cancellation is not confirmed, it records gateway-target-unavailable on the closed receipt. Unmatched workflow.dispatch results are never replayed; if a unique correlated run cannot be established within Gateway's bounded finalization, the receipt is closed as unconfirmed rather than quarantined as an open operator task.

## Security

Evidence must never contain tokens, authorization headers, raw request/response payloads, private keys, or unbounded error bodies. Existing actor authorization, target installation scoping, expected-SHA preconditions, per-target serialization, and branch/ruleset protections remain mandatory.
