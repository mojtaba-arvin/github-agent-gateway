# ADR-0005: Measure queue scan cost and preserve unresolved outcome auditability

- Status: Accepted
- Date: 2026-12-11
- Related: [ADR-0002](ADR-0002-request-lifecycle-reconciliation.md), [ADR-0003](ADR-0003-bounded-sequential-queue-batches.md), [Issue #2510](https://github.com/mojtaba-arvin/github-agent-gateway/issues/2510)

## Supersession

[ADR-0009](ADR-0009-gateway-delivery-finalization-boundary.md) supersedes the open manual-review Issue model for new requests. `gateway-manual-review` remains a legacy migration index only; unresolved new outcomes are closed receipts classified by `gateway-result-unconfirmed` and are never assigned or due-dated.

## Context

The queue is durable and sequential, but repeated scans and per-Issue comment reads can consume API capacity. Optimizing without a baseline risks weakening request validation or terminal-result reconciliation. Manual-review records also need a stable operator discovery path after they are removed from the admission queue.

## Decisions

### 1. Measure before optimizing

Every queue drain records sanitized counters for:
- total scan elapsed milliseconds;
- Issues scanned and request count selected;
- API calls split into reads and writes;
- Issue collection pages and Issue-comment pages;
- exact Gateway Actions run lookups;
- API errors and rate-limit responses;
- oldest selected request wait time;
- manual-review records surfaced.

Do not log request bodies, raw comments, credentials, or target payloads. Metrics are control-plane operational evidence, not an authorization cache.

### 2. Keep manual review separate from admission

- gateway-request remains the admission/discovery label.
- Legacy manual_review records may temporarily remain indexed under gateway-manual-review during migration.
- New unresolved outcomes are finalized as closed `gateway-result-unconfirmed` receipts after the structured evidence notice is published.
- The scanner reads legacy indexes only for bounded migration and deduplicates by Issue number.
- The report lists finalized unconfirmed receipt IDs and bounded sanitized reasons; it does not assign an owner or due date.
- No new Gateway request is left open for manual review, and no ambiguous mutation is automatically replayed.

### 3. Preserve exact live reads at safety boundaries

No stale cache may authorize Apply, confirm an actor, validate the request digest, correlate a queue run, or reconcile a terminal result. Any future cache is advisory only and must be revalidated against live GitHub state before a state transition.

### 4. Optimize only from measured evidence

After collecting representative runs:
- identify the dominant read/write/page cost;
- reduce redundant reads only when exact request and run identity checks remain live;
- retain bounded pagination and fail-closed behavior;
- add load and recovery tests before changing scan cadence, batch size, or retry semantics.

No API reduction is accepted if it makes an ambiguous request eligible for replay or hides manual-review work.

### 5. Make the queue wake-up path observable and recovery-independent

- The serialized Apply workflow owns admission and the one-time continuation dispatch. Its continuation depends on discovery and the Apply batch only; it must not wait for the recovery workflow or a recovery Runner.
- Lease reconciliation runs in a separate scheduled workflow with its own concurrency group. Recovery remains read/reconcile-only and cannot admit queued requests.
- Every active scan records the oldest queued request age, oldest due-queued age, the count of due requests, and a bounded list of due requests not selected. Queue age uses the marker's `queued_at`/`admitted_at` timestamp when present, otherwise the source Issue creation time as a conservative proxy. Each decision contains only the Issue number, a sanitized bounded reason, and retry timestamp; never log request bodies, comments, credentials, or target payloads.
- Record the next continuation trigger, the next configured queue-schedule fallback time, and the actual continuation dispatch-accepted timestamp. Same-group inbox self-dispatch suppresses a duplicate continuation; a queued recovery Runner never does.
- Record the current runner/job/run metadata plus bounded queued/in-progress/waiting/pending/requested run counts for both queue and recovery workflows. These observations are diagnostic only and never authorize or suppress Apply.
- A regression test must model a due request while recovery is queued and prove exactly one continuation decision is produced independently of recovery status.

### 6. Inventory and safely reconcile stale repository-wide queued runs

- Every queue observation includes a bounded repository-wide queued-run inventory (up to 100 observed, 10 reported) with run ID, workflow, event, branch, creation time, and age.
- Source association is attempted for at most the three oldest runs beyond the five-minute threshold. Pull-request runs are linked by exact head branch; issue-comment runs by exact display title; workflow-dispatch runs by their run ID and Gateway request marker.
- A run is a stale candidate only when its associated source Issue/PR is terminal or its source branch is missing and no active source remains. Open source work is active; missing or conflicting evidence is ambiguous.
- Automatic cancellation is permitted only for a stale candidate whose exact run is still queued, whose identity and creation time are unchanged on read-back, and whose complete job inventory contains zero assigned jobs. A pending GH-002 cancellation request remains manual-review-required. One closed prior cancellation attempt (including a 409 conflict) may be retried only after re-reading the exact run and job inventory; the run must still be queued, unchanged, and have zero jobs. More than one prior closed attempt is manual-review-required, preventing unbounded retries. If the single retry returns 409, re-read the exact run and jobs again; keep it manual-review-required, and if it is the Apply worker still queued, do not dispatch a replacement that could overlap it. The executor records cancellation only after GitHub reports completed/cancelled. Assigned jobs, state changes, incomplete evidence, and ambiguous sources remain untouched for manual review.
- Repository-wide cancellation excludes the current Apply queue, lease-recovery, and manual-review workflows. A sample-limited inventory defers any claim that broad cleanup is complete, but does not suppress cancellation of an individually observed stale candidate when its source is terminal/missing and exact run identity plus a complete zero-job inventory are revalidated. Report the sample limit and remaining inventory uncertainty.
- The Preview wake path separately reconciles only the exact durable Apply workflow: a queued run older than five minutes may be cancelled only when its exact workflow identity is revalidated and it has zero assigned jobs. In-progress runs and queued runs with jobs remain active and suppress another wake-up.
- After cancellation, re-read queued and in-progress runs for the exact durable Apply workflow. Dispatch exactly one replacement queue scan only when both inventories are empty; otherwise preserve the current serialized worker and defer to the scheduled scanner. Never force-cancel or create overlapping Apply workers.

## Initial live baseline

Two sequential live queue scans after instrumentation (2026-12-11):

| Metric | Run 48765893830 | Run 48766040898 |
|---|---:|---:|
| Issues scanned | 146 | 147 |
| Requests selected | 5 | 5 |
| Scan elapsed | 56,895 ms | 52,107 ms |
| API calls | 119 | 113 |
| API reads | 82 | 92 |
| API writes | 37 | 21 |
| Issue pages | 3 | 3 |
| Comment pages | 69 | 74 |
| Actions run lookups | 10 | 15 |
| Rate-limit responses | 0 | 0 |
| Manual-review records surfaced | 13 | 13 |

These two samples establish an initial baseline, not a statistically representative performance target. The high comment-page volume is a candidate for investigation, but no read reduction is approved until more runs confirm the dominant cost and exact live validation remains intact.

## Apply duplicate-validation baseline and safety decision

Five sequential Apply jobs in queue run 48768526166 produced the following live measurements:

| Issue | Duplicate-validation elapsed | Issue pages / items | Comment pages / items |
|---|---:|---:|---:|
| #2473 | 19,126 ms | 20 / 1,966 | 1 / 1 |
| #2475 | 18,860 ms | 20 / 1,966 | 1 / 1 |
| #2477 | 19,595 ms | 20 / 1,966 | 1 / 1 |
| #2478 | 19,596 ms | 20 / 1,966 | 1 / 1 |
| #2479 | 18,406 ms | 20 / 1,966 | 1 / 1 |

Mean elapsed time: **19,117 ms per Apply**. A five-request sequential batch therefore spends approximately **95.6 seconds** in this duplicate-validation step alone. The scan reads all open and closed Issues; it does not rely on search indexing.

### Decision: retain the exact live Apply-boundary check

Do not move this scan into queue discovery or reuse a batch snapshot. A duplicate Issue can be created after discovery and before a later sequential Apply job; the earlier snapshot would then be stale at the authorization boundary. GitHub Search is also not an authoritative uniqueness ledger.

The current cost is material, but the safety invariant takes priority. A future optimization requires a separately reviewed atomic claim design that also handles confirmed rate-limit retries without allowing ambiguous or partially applied requests to replay. Until that design is proven with concurrency and recovery tests, retain the live full scan and its current fail-closed behavior.

## Acceptance

- Unit tests cover metric counters and manual-review report/index behavior.
- CI reports exact queue metrics without sensitive request content.
- A live queue run demonstrates metrics and a persistent manual-review index.
- A later optimization proposal cites measured baseline data and retains all ADR-0002 safeguards.

## Queue dispatch runner-hop reduction

Live evidence recorded in issue #6843 showed the queue-discovery job completing while the separate Apply-dispatch job remained queued without a runner. That second runner assignment boundary delayed dispatch after a request had already been admitted and leased.

The durable queue now performs the dispatch step in the same protected discovery job immediately after lease acquisition. The exact duplicate-validation boundary, request idempotency, lease ownership, and target Apply workflow remain unchanged. The continuation job depends only on the discovery job, and lease recovery remains an independent workflow. This removes the avoidable second runner hop without weakening admission or replay protections.


## Pending no-op Batch Admission recovery — 2026-12-28

The repository can accumulate `status=pending` workflow runs for
`.github/workflows/gateway-inbox-batch-admission.yml`. Ordinary Gateway
Request Issues trigger the workflow but fail its `gateway-batch:v1` body
filter. These runs have no jobs and perform no useful work. The underlying
`gateway-request:v1` Issues remain durable and are processed by the normal
Apply queue. They are distinct from an active batch admission and from an
assigned runner job.

The recovery workflow may cancel this narrow class only when all of the
following are freshly verified:

1. Exact workflow name/path `Gateway Batch admission` /
   `.github/workflows/gateway-inbox-batch-admission.yml`, event `issues`,
   branch `main`, and status `pending`.
2. Exact `display_title` begins `[Gateway Request]` and resolves to exactly
   one Issue in the same repository.
3. That source Issue body begins `gateway-request:v1`; `gateway-batch:v1`
   and every unknown or ambiguous body are ineligible.
4. The run is older than the stale threshold and the complete job inventory
   reports zero jobs.
5. The same run identity (workflow ID/path, event, branch, creation time,
   title, head SHA) and zero-job inventory are re-read immediately before
   mutation.

The recovery first calls the normal cancel endpoint. Only after a 409 and a
second exact identity/zero-job read-back may it call the documented
`force-cancel` endpoint. It never deletes these workflow-run records. If
force-cancel also conflicts, the outcome is manual review and no further
mutation is attempted in that invocation. A later scheduled invocation may
reconsider only after fresh source, run-identity, age, and zero-job validation;
prior evidence is never reused. The source Gateway Request Issue is never
closed or mutated by this cleanup.

The scheduled recovery inventory inspects up to ten oldest candidates and
attempts at most five verified cancellations per invocation. The manual
recovery input also accepts at most five exact run IDs per invocation. This is
not a general permission to cancel pending workflows: no-op Batch Admission
body/title/path matching is mandatory. Real `gateway-batch:v1` admissions, any
run with an assigned job, and every ambiguous source remain untouched.


An owner may also start this recovery immediately with a repository-local
`[Gateway Recovery]` Issue whose first body line is `gateway-recovery:v1` and
whose `run_ids=` field lists one to five exact run IDs. The recovery workflow
accepts this issue-opened event only when the author login matches the
repository owner; its validation script re-fetches the Issue and verifies the
author ID against `.github/control-plane-policy.json` `trusted_actor_ids`,
the open Issue/title/body marker, and the bounded unique ID list. This trigger
runs under the separate `gateway-stale-run-recovery` concurrency group; it
does not depend on or acquire the blocked Apply queue group. Ordinary Issues
and untrusted recovery requests are skipped.


Generic pending queue-drain scans are also coalescible because each scan reads
the durable queue at execution time and, when more work remains, dispatches
its own continuation. The recovery inventory matches only
`.github/workflows/gateway-inbox-queue.yml`, `workflow_dispatch`, branch
`main`, and the exact run-name prefix
`Gateway Issue Inbox Apply queue / queue-drain-`. It keeps the newest pending
scan and considers only older duplicates at least 120 seconds old. Each
candidate must have a complete zero-job inventory and an unchanged exact run
identity immediately before normal cancellation; force-cancel is permitted
only after a 409 and a second zero-job read-back. The inventory attempts at
most twenty candidates and verifies at most ten cancellations per invocation.
It never deletes run records. Targeted `queue-target-terminal-` runs,
operation-specific recovery scans, Apply runs, and all other workflow names
are excluded. The retained scan re-reads live queue state and continues the
normal bounded dispatch chain if work remains.
