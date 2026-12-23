# Gateway reconciliation case model

## Canonical case and idempotency

The original Gateway request Issue remains the canonical reconciliation Issue. A queue event does not create a second Issue. Instead, it indexes one case on the source Issue with a stable case ID derived from:

- repository,
- source Issue number,
- immutable request ID,
- immutable request-body digest,
- typed reconciliation reason code.

The notice comment carries `<!-- gateway-reconciliation-case:<case-id> -->`. Before publishing or updating a notice, the queue scanner searches the source Issue's comment history for that marker. Repeated delivery updates the existing evidence notice and increments the duplicate-suppression counter; it does not create another case or owner notification. The `gateway-reconciliation-required` label and owner assignment are idempotent as well.

## Reason taxonomy

| Reason code | Minimum evidence |
|---|---|
| `unknown_mutation_outcome` | request identity, target repository, exact workflow run, mutation count and mutation-evidence digest |
| `reachable_partial_write` | request identity, target repository, exact workflow run, mutation count and mutation-evidence digest |
| `source_identity_mismatch` | source Issue, request digest, expected actor ID and observed actor ID |
| `request_identity_mismatch` | request identity, target repository and exact mismatching fields |
| `duplicate_possible_execution` | request identity, target repository and duplicate Issue number |
| `target_run_uncorrelated` | request identity, target repository and exact workflow run |
| `invalid_request_contract` | source Issue, request digest and validation failure code |
| `authorization_invalid` | source Issue, request digest and authorization failure code |
| `queue_lease_unresolved` | request identity, queue run ID and lease deadline |
| `max_retries_exceeded` | request identity and queue attempt |

Missing required evidence is recorded explicitly in `missing_evidence`; the case is not silently downgraded to a less serious reason. Unknown failure codes map to `operational_state_uncertain`.

## Resolution and no-reachable-change

A no-reachable-change result is accepted only from a verifier registered for the exact operation. The proof must state `verified=true`, `no_reachable_change=true`, `automatic_replay_allowed=false`, zero reachable mutations, at least one read-back, a SHA-256 evidence digest, and a target-state SHA. Unknown verifier IDs or incomplete proofs remain open for owner review.

The legacy Bootstrap GH-021 blob-only proof remains the only currently registered no-reachable-change verifier. REST Git-object-only and pre-dispatch workflow claims remain unregistered until concrete, trusted producers independently verify the mutation journal and exact target read-back; a target-supplied `reconciliation` object is not sufficient. No reconciliation path replays a possibly accepted mutation.

## Metrics

Each queue run reports:
- case creations indexed and reason-code counts,
- owner notices and duplicate events suppressed,
- open-case count by reason,
- oldest and average open-case age,
- due cases and queue saturation ratio,
- resolution outcomes by reason,
- verified no-reachable-change false-positive count and rate.

Metrics are emitted with the queue-run artifact and step summary. They are per-run observations; downstream dashboards should aggregate the retained artifacts rather than treating a single scan as a cumulative counter.
