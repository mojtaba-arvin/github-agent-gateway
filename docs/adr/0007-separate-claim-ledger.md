# ADR 0007: Separate durable idempotency claims from the Gateway repository

- Status: accepted
- Date: 2026-12-14
- Tracking: [Issue #5371](https://github.com/mojtaba-arvin/github-agent-gateway/issues/5371)
- Supersedes: the storage-location decision in ADR 0006; ADR 0006's safety guarantees remain in force until the migration is complete.

## Context

ADR 0006 established Git tag refs in the Gateway repository as atomic uniqueness claims for Apply requests and selected idempotent operations. This closes a real concurrency race that read-only duplicate searches and per-target workflow concurrency cannot close.

The implementation has produced a large operational tag namespace in the product repository. These refs are not product releases, but their volume obscures the repository's release/tag surface and couples claim persistence to the Gateway source repository. The claim records are intentionally durable tombstones; deleting them casually would permit previously admitted requests to be replayed.

The replacement must preserve the existing safety properties while respecting the current operating model: GitHub App, GitHub Issue Inbox, and GitHub Actions. Introducing an always-on external service or database runtime is not part of this decision.

## Decision

1. **Separate claim storage from the Gateway source repository.** New durable claims will be stored in a dedicated private GitHub Ledger repository, distinct from `mojtaba-arvin/github-agent-gateway`.
2. **Keep the Gateway GitHub-native.** The current execution model remains GitHub App + Issue Inbox + Actions. This ADR does not introduce a hosted database, external MCP server, local runner, or always-on service.
3. **Decouple claim semantics from storage.** Implement a storage-neutral claim interface with the minimum operations needed by the controller: acquire a claim atomically, look up an existing claim, reconcile an ambiguous result, and report claim status. The operation executor must not construct storage-specific refs or know Ledger implementation details.
4. **Preserve atomic uniqueness.** The Ledger adapter must provide a single-winner atomic acquire for a deterministic request/idempotency key. Read-before-write is not an acceptable substitute. If the selected GitHub primitive cannot demonstrate this property under concurrent writes, migration must not proceed.
5. **Preserve fail-closed behavior.** A conflict or ambiguous write is resolved by read-back only. A matching owner/run may be recovered; a claim owned by another execution is rejected; unavailable or inconclusive read-back fails closed. Never retry an ambiguous create blindly.
6. **Preserve claim ordering.** Claims must be acquired before minting target-repository credentials and before invoking any target-side executor.
7. **Preserve the existing key semantics.** Request claims continue to protect every Apply execution. Idempotency claims continue to protect the operations covered by ADR 0006, including Bootstrap Apply, template-update Apply, and workflow dispatch. Explicit idempotency keys and derived semantic keys retain their documented behavior.
8. **Retain legacy claims.** Existing `gateway-claims-*` tags in the Gateway repository remain immutable compatibility/tombstone records during and after cutover. They must not be deleted as part of routine cleanup.
9. **Use a single writer at cutover.** Before enabling Ledger writes, all old controller paths must be disabled or routed through the new controller. Dual-read of legacy claims plus Ledger claims is allowed during migration; simultaneous independent writers to the legacy and new stores are not. New writes after cutover go only to the Ledger.
10. **Do not add expiry or automatic garbage collection yet.** Moving records to another repository separates operational concerns but does not reduce the number of durable records. Any retention/expiry policy requires a separate ADR, explicit replay-risk analysis, and evidence that expired claims cannot make a side effect execute twice.
11. **Keep a future database option open.** The storage-neutral interface should permit a later adapter backed by a database with a unique constraint if scale, retention, queryability, or operational requirements justify introducing a managed data service. That future option is not authorization to provision one now.

## Migration plan and safety gates

Migration is a separate implementation effort and must proceed through the normal pull-request path.

1. Specify the Ledger repository's ownership, visibility, App installation scope, and least-privilege permissions. Do not put credentials in source files or target repositories.
2. Specify and test the Ledger atomic-claim primitive. Verify that the exact GitHub API operation used is supported for the chosen record type and namespace; do not assume arbitrary Git ref namespaces are accepted.
3. Introduce the storage-neutral interface and a Ledger adapter behind a disabled feature flag/configuration gate. Keep the existing adapter operational.
4. Add legacy-claim lookup and reconciliation so a request already claimed under ADR 0006 cannot be admitted as new after cutover.
5. Add deterministic concurrency tests (at least 100 simultaneous attempts for one key), different-key isolation tests, ambiguous response/read-back tests, network interruption tests, process-crash recovery tests, partial-acquisition tests, and replay tests.
6. Add a GitHub integration acceptance that exercises concurrent attempts against the actual Ledger repository and records the winning claim, rejected attempts, and read-back evidence. Mock-only tests are insufficient for the live atomicity gate.
7. Cut over to one writer only after the integration acceptance passes. Keep legacy read compatibility throughout the defined migration window and verify that new claims no longer create tags in the Gateway source repository.
8. Verify end-to-end that duplicate requests cannot execute the target side effect twice, including after controller crashes and ambiguous GitHub API responses.

If any gate fails, retain the ADR 0006 implementation and stop the cutover. Do not delete legacy claims or weaken duplicate protection to complete the migration.

## Consequences

### Positive

- Operational claim records no longer accumulate in the Gateway product repository's tag namespace.
- Claim persistence is isolated from product release/version tags and ordinary source-repository maintenance.
- The controller and executor depend on a storage contract rather than a specific tag naming scheme.
- The design remains compatible with the current GitHub-native operating model and leaves room for a future database adapter.

### Trade-offs and limitations

- The Ledger will still accumulate durable records; separation is not a retention solution.
- A separate private repository introduces ownership, App installation, permission, availability, and operational responsibilities that must be explicitly configured.
- GitHub integration tests are required to establish the actual concurrency guarantee; local mocks cannot prove it.
- Legacy records must remain available for compatibility and replay protection.

## Alternatives considered

- **Keep all claims in the Gateway repository:** rejected as the long-term arrangement because it continues coupling operational state to the product repository.
- **Use a separate private Ledger repository:** selected as the GitHub-native separation boundary, subject to proving the atomicity of the chosen GitHub primitive.
- **Use a database with a unique constraint immediately:** technically attractive for uniqueness, querying, retention, and scale, but deferred because it introduces a managed data service/runtime outside the current operating model.
- **Use Actions concurrency alone:** rejected because workflow concurrency is not a durable, globally scoped idempotency ledger and does not provide the required persistent uniqueness record.
- **Use Issue labels or comments:** rejected because they do not provide an atomic unique-key constraint.
- **Automatically release claims after completion:** rejected because a timeout or crash after a target-side effect could permit unsafe replay.

## Relationship to ADR 0006

ADR 0006 remains the active implementation contract until the migration gates above pass. Its guarantees—atomic single-winner acquisition, fail-closed ambiguity handling, claim-before-credentials ordering, hashed metadata, and durable tombstones—are not weakened by this decision. ADR 0007 changes the intended long-term storage boundary, not the safety model.
