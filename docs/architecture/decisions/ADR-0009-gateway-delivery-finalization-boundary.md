# ADR-0009: Finalize Gateway request Issues at the confirmed delivery boundary

- Status: Accepted
- Date: 2026-12-24
- Owners: Gateway maintainers
- Related: [ADR-0002](ADR-0002-request-lifecycle-reconciliation.md), [ADR-0004](ADR-0004-target-workflow-lifecycle.md), [ADR-0008](ADR-0008-event-driven-manual-review-reconciliation.md), [Issue #14786](https://github.com/mojtaba-arvin/github-agent-gateway/issues/14786)

## Context

Gateway request Issues had been left open while a dispatched target workflow was still running or had not yet reached a business/product postcondition. That made Gateway appear responsible for work owned by the target repository and its agent. It also caused `gateway-reconciliation-required` to be used for target execution progress rather than ambiguity in Gateway's own operation.

## Decision

1. A Gateway request Issue is the durable receipt for the Gateway control-plane operation only.
2. Gateway owns request validation, authorization, idempotency, dispatch, exact dispatch correlation, publication of its result, and reconciliation of ambiguous Gateway mutations.
3. The target repository and its agent own task execution, tests, PR/Issue lifecycle, product semantics, acceptance, and remediation.
4. A `dispatched` result is terminal Gateway success only when the exact target run is uniquely correlated to the request identity, target repository, workflow ID/path, requested ref, and run ID. Publish/reconcile the result and close the Gateway request Issue as `completed` without waiting for target workflow completion.
5. The target run's queued/in-progress/success/failure/cancelled/unavailable state may be recorded separately, but must never delay or reopen the Gateway request Issue.
6. Missing or mismatched dispatch identity is recorded as an unconfirmed Gateway outcome. Gateway may perform bounded read-only diagnostics during the request-finalization pass, but it does not create an open human-review task. Never blindly redispatch an ambiguous mutation.
7. A GH-021 self-adoption Preview that returns a terminal `BLOCKED` result with explicit `no_writes=true`, `writes_performed=false`, empty operations/changed paths, and zero mutation evidence is a completed Preview request. This does not claim that adoption succeeded.
8. `gateway-reconciliation-required` is deprecated for new requests. An unresolved Gateway outcome is recorded in a structured `gateway-reconciliation:v1` notice, classified with `gateway-result-unconfirmed`, and the source Issue is closed as `not_planned`. The label is an audit/search index on a closed receipt, not a work queue.
9. Gateway must not assign an owner or due date, or leave a request Issue open, solely because an outcome is ambiguous or a future agent inspection may be useful. A later agent can explicitly inspect closed receipts carrying `gateway-result-unconfirmed`; that does not reopen the Gateway request.

## State ownership

| Concern | Owner | Gateway Issue effect |
|---|---|---|
| Request validation / authorization | Gateway | Terminal rejection closes as `not_planned` after result publication |
| Dispatch acceptance and exact run correlation | Gateway | Confirmed dispatch closes as `completed` |
| Ambiguous Gateway mutation or missing run identity | Gateway | Record unresolved evidence, close as `not_planned`, retain `gateway-result-unconfirmed` audit label |
| Target execution and workflow conclusion | Target | No effect after confirmed dispatch |
| Target tests, PR/Issue, product acceptance | Target | No effect after confirmed dispatch |
| Target remediation and retries | Target agent | New/target-side lifecycle; never reopen Gateway receipt |

## Required invariants

- Gateway Issue closure is based only on the terminal result of the Gateway-owned operation and successful publication/reconciliation of that result.
- `dispatched` means delivery was accepted and the exact run was correlated; it never claims target task success.
- Target status and business/product state are not inputs to `close_reason_for_result`.
- Exact dispatch correlation resolves a previously ambiguous dispatch regardless of target run status/conclusion.
- Missing, conflicting, or mismatched identity is finalized as an unconfirmed Gateway outcome; no automatic replay is authorized.
- No unresolved Gateway request is kept open or assigned for human reconciliation; any later investigation starts from its closed audit receipt.
- Observer events are read-only and cannot mutate Gateway terminal outcomes or reopen finalized requests.

## Verification

Regression tests cover queued, in-progress, successful, failed, and cancelled exact target runs; missing/mismatched identity; terminal closure policy; and preservation of target state as observational evidence only.
