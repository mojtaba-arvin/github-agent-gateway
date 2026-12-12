# ADR 0006: Atomic uniqueness claims for Gateway Apply

- Status: accepted
- Date: 2026-12-12

## Context

The duplicate validator performs bounded GraphQL searches and fails closed on incomplete or rate-limited results. Those searches are valuable defense in depth, but they are read-only and cannot serialize two requests that arrive at the same time. The Apply workflow supports both reusable invocation and workflow dispatch; its per-target concurrency group does not serialize requests aimed at different target repositories. Two concurrent requests could therefore pass the same preflight search before either source Issue becomes visible to the other.

## Decision

Use GitHub Git tag refs in the Gateway repository as durable atomic uniqueness claims:

- Every Apply execution claims `refs/tags/gateway-claims-request-<sha256(request_id)>`.
- Bootstrap Apply and template-update Apply additionally claim `refs/tags/gateway-claims-idempotency-<sha256(idempotency_key)>`.
- Bootstrap previews do not claim idempotency keys.
- The claim token is scoped to the Gateway repository and requests only metadata:read and contents:write.
- The claim controller is checked out from the current protected default branch into an isolated workspace path; the registered operation executor remains pinned to the Gateway SHA captured at admission. This keeps the security guard current without changing the reproducibility of the operation implementation.
- The workflow creates a small metadata commit and then creates the deterministic tag ref. GitHub's create-ref operation is the atomic uniqueness boundary: only one concurrent creator can establish a given ref.
- A 409/422 or ambiguous create response triggers read-back only. If the tag belongs to the same workflow run and attempt, the result is recovered as success. If it belongs to another run, the request is rejected. If read-back is unavailable, the workflow fails closed and requires manual review; it never retries the ref creation automatically.
- Request and idempotency claims are acquired before minting any target-repository token or invoking the operation executor.
- Claims are durable tombstones. They are not automatically deleted or released after success or failure. A partial failure after the request claim leaves that claim in place, preventing an unsafe replay.

The tag names and commit metadata contain hashes rather than raw request IDs or idempotency keys. The tags are outside the existing `v*` product-release tag ruleset and outside branch lifecycle inventory.

## Consequences

The GraphQL duplicate checks remain mandatory as an early, user-friendly rejection path; atomic refs close the concurrency race. Direct workflow dispatch is subject to the same claim boundary as queue-driven Apply. Ambiguous writes and partial claim acquisition fail closed and require operator reconciliation. Claim tags must be retained as durable uniqueness records and must not be included in routine branch or release cleanup.

## Alternatives considered

- Search-only validation: rejected because concurrent readers can both observe no duplicate.
- GitHub Issue labels/comments: rejected because they do not provide an atomic unique-key constraint.
- Branch refs: technically viable, but they pollute branch lifecycle inventory and branch cleanup.
- Automatic claim release: rejected because a timeout after a remote side effect can make replay unsafe.
