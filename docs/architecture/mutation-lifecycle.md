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

If delivery or read-back is ambiguous, do not replay a non-idempotent write. Keep the durable claim, publish RESULT_UNCONFIRMED, remove the request from automatic queue admission, and quarantine it under gateway-manual-review. The request remains open until operation-specific read-only reconciliation against the exact target and resource identity produces a verified terminal observation. For workflow.run.cancel, the target observer scans authenticated RESULT_UNCONFIRMED records, revalidates the original request digest and exact run identity, and closes the request only after the target run is observed as completed/cancelled. A queued or still-running run, an unavailable run, or a terminal conclusion other than cancelled remains in manual review. Unmatched workflow.dispatch results are never replayed; they remain quarantined for operator review until a unique correlated run is independently established.


### Typed manual-review reasons

The manual-review index assigns one stable reason code; free-form text is explanatory only:

- `SOURCE_ADMISSION_IDENTITY_MISMATCH`: the source Issue, immutable admission record, request digest, actor, Gateway revision, or target repository identity disagrees. Preserve the exact request identity and expected/observed identity evidence.
- `REACHABLE_PARTIAL_WRITE`: at least one accepted mutation can change a reachable repository resource (for example a tree, commit, ref, Issue, pull request, release, or contents path). Preserve the complete mutation journal and exact target-state read-back.
- `NO_REACHABLE_CHANGE`: the complete accepted mutation evidence contains only Git blob-object creation and no reachable tree, commit, or ref write. Preserve the full journal and proof that no reachable write occurred; never replay automatically.
- `UNKNOWN_MUTATION_OUTCOME`: the available evidence cannot prove either the requested postcondition or the absence of a reachable change. Require an operation-specific semantic read-back; HTTP status or a successful GET transport alone is insufficient.

Every reconciliation notice records `reason_code`, `required_evidence`, and `evidence_missing`. Missing evidence keeps the request in manual review. The scheduled summary reports the current scan's issue counts by reason code; these are not lifetime or resolution-rate metrics. No reason code grants mutation or retry authority.

## Security

Evidence must never contain tokens, authorization headers, raw request/response payloads, private keys, or unbounded error bodies. Existing actor authorization, target installation scoping, expected-SHA preconditions, per-target serialization, and branch/ruleset protections remain mandatory.
