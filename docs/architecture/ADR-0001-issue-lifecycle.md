# ADR-0001: Separate execution outcomes from Issue closure

- **Status:** Accepted
- **Date:** 2026-12-11
- **Decision owners:** Gateway maintainers

## Context

The Issue Inbox has two separate terminal paths: protocol results and deterministic executor failures. A legacy failure-finalization helper incorrectly mapped deterministic non-retryable executor failures to `state_reason=completed`, even when the published result was `Status: failed` (for example `EXECUTOR_REJECTED / STALE_DEFAULT_BRANCH_SHA`). That misrepresented an unsuccessful request attempt as successful work.

## Decision

Execution outcome and Issue closure are separate concerns.

The centralized `gateway.issue_lifecycle` policy distinguishes successful completion from a terminal request attempt:

| Result / executor outcome | Issue action |
| --- | --- |
| Successful `ok` result | Close with `completed` |
| Explicit cancellation, request rejection, or duplicate | Close with `not_planned` |
| Deterministic non-retryable executor failure (for example `STALE_DEFAULT_BRANCH_SHA`) | Close with `not_planned`; the failed attempt is terminal and a corrected request may be submitted |
| Classified non-retryable pre-execution failure (`PRE_EXECUTION_FAILURE`) after publishing its failure result | Close with `not_planned`; the registered executor did not run, so no target operation was performed |
| Retryable pre-execution failure | Keep open for safe retry; do not infer terminality from the absence of executor writes alone |
| Retryable pre-execution, ambiguous post-write, transport, rate-limited, unclassified, partial, dispatched, queued, running, or unknown outcome | Keep open for retry or reconciliation |
| GH-021 read-only Preview with proven no-write terminal `BLOCKED` / non-retryable Preview failure | Close only the request tracker with `completed`; this does not mean adoption succeeded |

A sanitized failure result is still published to the source Issue. It includes the existing bounded diagnostic fields and correlated workflow URL; sensitive request data and raw GitHub response bodies remain excluded.

Rate-limited requests continue through the existing retry queue. Privacy cleanup remains a separate policy path: when a request must be redacted under the privacy policy, the workflow may close it with `not_planned` as part of that explicit cleanup action, not as an execution-failure classification.

## Consequences

- A failed executor attempt is never mislabeled as successful completion; deterministic non-retryable attempts close as `not_planned` after the failure result is published.
- Retryable and ambiguous outcomes remain open for reconciliation.
- Successful requests retain the existing automatic completion behavior.
- Cancellation and terminal request rejection have explicit `not_planned` closure policies.
- Unknown or newly introduced result statuses fail safe by leaving the Issue open.
- The policy is unit-tested independently and the workflow regression test guards against reintroducing automatic failure closure.

## Follow-up

A future change may add a durable execution ledger and richer retry state machine. This ADR does not claim that those facilities already exist; it fixes the incorrect lifecycle mapping while preserving the current Issue-comment audit record and retry mechanism.

## Ordinary engineering Bug Issues

This ADR governs Gateway Inbox execution and tracker records only. It does not define the lifecycle of ordinary engineering Issues, even when they carry the `bug` label.

- The `bug` label is classification metadata, not a completion signal or an execution request.
- An ordinary Bug remains actionable until its defect is verified fixed or it receives an explicit, evidence-backed duplicate, out-of-scope, withdrawn, or deferred disposition.
- A failed Gateway request or target workflow is a separate execution outcome. Closing its request/tracker record must never implicitly close a linked engineering Bug.
- A successful Gateway request, closed PR, or merged PR is not by itself proof that a Bug's acceptance criteria passed.
- Bug closure requires the exact merged correction (or equivalent verified correction), acceptance evidence, and a durable Issue-thread explanation. Unknown or incomplete evidence fails safe and leaves the Bug open.
- Repository-wide Bug triage, assignment, blocker hygiene, and backlog reconciliation follow the canonical [Bug Issue Lifecycle](https://github.com/mojtaba-arvin/github-repository-bootstrap/blob/main/docs/architecture/bug-issue-lifecycle.md), subject to stronger target-local governance.

The existing `gateway.issue_lifecycle` functions must remain scoped to authenticated Gateway execution results; do not extend them to infer ordinary engineering Issue completion from labels, age, or PR metadata.
