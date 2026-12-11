# ADR-0001: Separate execution outcomes from Issue closure

- **Status:** Accepted
- **Date:** 2026-12-11
- **Decision owners:** Gateway maintainers

## Context

The Issue Inbox workflow previously mapped a published terminal execution failure to GitHub's `closed` state with `state_reason=not_planned`. It also mapped a protocol result with status `error` to the same close reason.

GitHub's `not_planned` reason describes a decision not to pursue the Issue. It does not describe an attempted operation that failed. Conflating execution outcome with Issue lifecycle loses actionable work and misrepresents the operator's intent.

## Decision

Execution outcome and Issue closure are separate concerns.

The centralized `gateway.issue_lifecycle.close_reason_for_result` policy permits only explicit closure intents:

| Result status | Issue action |
| --- | --- |
| `ok` | Close with `completed` |
| `cancelled` | Close with `not_planned` |
| `error`, `failed`, `partial`, dispatched, queued, running, or unknown | Keep open |

A sanitized failure result is still published to the source Issue. It includes the existing bounded diagnostic fields and correlated workflow URL; sensitive request data and raw GitHub response bodies remain excluded.

Rate-limited requests continue through the existing retry queue. Privacy cleanup remains a separate policy path: when a request must be redacted under the privacy policy, the workflow may close it with `not_planned` as part of that explicit cleanup action, not as an execution-failure classification.

## Consequences

- Technical failures remain visible and actionable instead of being silently represented as unplanned work.
- Successful requests retain the existing automatic completion behavior.
- Cancellation has a distinct, explicit protocol result and closure policy.
- Unknown or newly introduced result statuses fail safe by leaving the Issue open.
- The policy is unit-tested independently and the workflow regression test guards against reintroducing automatic failure closure.

## Follow-up

A future change may add a durable execution ledger and richer retry state machine. This ADR does not claim that those facilities already exist; it fixes the incorrect lifecycle mapping while preserving the current Issue-comment audit record and retry mechanism.
