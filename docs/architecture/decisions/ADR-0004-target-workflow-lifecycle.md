# ADR-0004: Separate asynchronous target workflow lifecycle from Gateway dispatch

- Status: Accepted
- Date: 2026-12-11
- Owners: Gateway maintainers
- Related: [ADR-0002](ADR-0002-request-lifecycle-reconciliation.md), [ADR-0003](ADR-0003-bounded-sequential-queue-batches.md), [Issue #2509](https://github.com/mojtaba-arvin/github-agent-gateway/issues/2509)

## Context

A Gateway request can dispatch a workflow in a target repository. GitHub accepts the dispatch request before the target run necessarily becomes visible, and the target workflow may continue long after Gateway Apply has published its result. Treating the dispatched result as target success collapses two independent state machines and can mislead operators.

A caller-supplied run URL or run ID is not trustworthy. A target run must be correlated to the exact Gateway request, request digest, repository, workflow definition, and resolved head SHA. The Gateway queue worker must not gain target-repository Actions permissions.

## Decisions

### 1. Keep Gateway and target lifecycle independent

- Gateway queue state describes admission and completion of the Gateway control-plane operation.
- Target lifecycle describes the independently executing target workflow.
- `dispatched` means the target dispatch was accepted and one exact run was correlated. This is terminal success for the Gateway delivery operation and closes the Gateway request Issue as `completed`; it does not mean the target run succeeded.
- dispatched_unmatched and already_dispatched are non-success outcomes and require manual review unless an exact run is independently correlated.
- Target lifecycle states are target_running, target_succeeded, target_failed, target_cancelled, and target_unavailable.
- Target observation must never rewrite the Gateway queue's terminal result, delay Gateway Issue closure, or reopen a finalized Gateway request Issue.
- Target execution status, conclusion, PR/Issue state, tests, and product acceptance are owned by the target repository and its agent. Gateway may record a read-only observation, but must not use it as a Gateway closure prerequisite.

### 2. Persist a separate authenticated correlation marker

The Apply workflow may publish gateway-target-run:v1 only after a gateway-result:v1 result with status dispatched has been produced and published.

The marker is authored by the Gateway Actions identity and contains:
- schema version;
- exact source request ID and SHA-256 request digest;
- exact target repository;
- target workflow ID and workflow path;
- target run ID and canonical HTTPS run URL;
- resolved head SHA, requested ref, and observed head branch;
- last observed target status and conclusion.

The marker is a discovery index and lifecycle record, not an authorization grant. Before acting on it, an observer must re-fetch the source Issue and marker comment, verify the Gateway Actions author, re-hash the exact request body, parse the request envelope, and compare request ID, digest, actor, and target repository. The gateway-target-run label is only an index.

### 3. Require exact run identity before publishing dispatched

The executor must correlate exactly one run from the exact target repository, workflow ID, workflow path, request ID, and resolved head SHA. The run URL must equal the canonical URL for that repository and run ID. For branch refs, the run's head branch must match the requested ref.

Zero matches, multiple matches, malformed identity, or a mismatch returns dispatched_unmatched. The executor never chooses the newest of multiple candidates and never redispatches to resolve ambiguity.

### 4. Observe with a short-lived target-scoped token

- The Gateway Issue scanner retains only Gateway control-plane permissions.
- A separate observer validates the Gateway marker and mints a short-lived GitHub App token scoped to exactly one target repository with Actions: read only.
- The observer reads only the exact target workflow run and verifies repository, run ID, workflow ID/path, head SHA/ref, and canonical URL again.
- Missing, inaccessible, or malformed target runs become target_unavailable; they are not treated as failure or permission to redispatch.
- Queued/in-progress runs remain target_running. Completed conclusions map to success, failure, or cancellation distinctly. These target states are observational only and do not alter the already-finalized Gateway delivery record.
- The observer updates the same Gateway-authored marker idempotently and emits only sanitized state and a trusted run link.

### 5. Preserve no-blind-replay and least privilege

- An accepted dispatch is never repeated because the run is delayed, unavailable, or ambiguous.
- already_dispatched is not a success state. It requires exact correlation or manual review.
- No target token is stored in Issue comments, artifacts, workflow outputs, or logs.
- No target Actions permission is added to the queue scanner token.
- Private target details and raw API responses are not copied into public Gateway logs.
- Manual recovery requires independent target-side inspection and a newly approved request; the observer cannot authorize replay.

## State model

    Gateway request Issue: queued -> dispatching -> closed(completed: dispatched)
                                                    -> manual_review (only when dispatch identity is missing/ambiguous)
    Target workflow:        not_observed -> target_running -> target_succeeded / target_failed / target_cancelled / target_unavailable

    Target workflow: not_observed -> target_running -> target_succeeded
                                                    -> target_failed
                                                    -> target_cancelled
                                     -> target_unavailable

The two state machines are independent. Target observation never changes Gateway queue state.

## Rollout and acceptance

1. Strengthen dispatch correlation and persist the separate trusted marker.
2. Add an observer that discovers labeled records, revalidates the original request and marker, and polls with a target-scoped Actions-read token.
3. Add idempotent terminal-state updates, safe unavailable-state handling, and operator-visible summaries.
4. Test foreign/malformed URLs, repository/workflow mismatch, digest mismatch, missing/delayed runs, terminal conclusions, duplicate observations, and no redispatch.
5. Verify one safe public target dispatch through target terminal completion.

Required CI and policy checks remain mandatory. No direct push to main, force-push, protection bypass, or weakened check is permitted.
