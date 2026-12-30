# ADR-0010: Durable batch envelopes for high-throughput read-only operations

- Status: Accepted for read-only batch v1; 100/minute capacity acceptance pending
- Date: 2026-12-27
- Owners: Gateway maintainers
- Tracking: [#17702](https://github.com/mojtaba-arvin/github-agent-gateway/issues/17702), [#13643](https://github.com/mojtaba-arvin/github-agent-gateway/issues/13643), [#9898](https://github.com/mojtaba-arvin/github-agent-gateway/issues/9898)
- Related: [ADR-0001](ADR-0001-gateway-control-plane-quota-isolation.md), [ADR-0002](ADR-0002-request-lifecycle-reconciliation.md), [ADR-0003](ADR-0003-bounded-sequential-queue-batches.md), [ADR-0006](ADR-0006-asynchronous-apply-dispatch.md), [ADR-0008](ADR-0008-api-and-actions-capacity-management.md), [ADR-0009](ADR-0009-gateway-delivery-finalization-boundary.md)

## Context

The current Issue Inbox represents one logical request with one GitHub Issue. A dispatched request also requires queue-state writes, a workflow dispatch, and a terminal receipt. Raising `queue_max_batch` or `dispatch_max_workers` does not remove this per-request content-generation cost.

GitHub's published [secondary rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api) state that content-generating requests are generally limited to 80/minute and 500/hour, including actions through the web UI, REST API, and GraphQL API. One hundred separate GitHub Issues per minute would be 6,000 Issue creations/hour before Gateway bookkeeping or execution. Therefore the current one-Issue-per-logical-request model cannot safely meet 100 logical requests/minute, regardless of its primary Core or GraphQL budget.

The current App installation has observed primary Core and GraphQL budgets of 12,300/hour, but those primary budgets do not override the secondary content-generation limit. A different durable envelope is required if the 100/minute target is to mean logical read-only subrequests rather than 100 separate GitHub Issues or 100 content-generating target mutations.

The read-only batch v1 protocol and recovery path are implemented and used for controlled cohorts. Acceptance of this architecture does not qualify the 100/minute throughput target or authorize changes to production concurrency defaults.

## Decision

### 1. Keep the Gateway repository as the durable control plane

- Do not introduce an external queue, database, broker, or control-plane service.
- A single Gateway Issue represents one bounded batch of logical subrequests.
- The batch Issue body is the immutable manifest; a workflow-authored marker comment records the current batch state and exact manifest digest.
- The Issue label is only a discovery index. The manifest digest and marker identity remain authoritative.
- The batch receipt follows ADR-0009: the Gateway Issue is finalized when the exact batch workflow dispatch is confirmed. Child execution outcomes are recorded separately and do not reopen the Gateway receipt.

The transport discriminator is the exact body prefix `gateway-batch:v1` and the reserved machine title prefix `[Gateway Batch]`; the issue-title policy, label policy, validator, tests, and workflows are implemented together.

### 2. Bound and validate the immutable manifest

A v1 manifest contains:

- `schema_version`, `batch_id`, creation timestamp, and canonical manifest digest;
- an optional manifest-bound `worker_count` integer from 1 to 5; it controls matrix shard count and defaults to four;
- an optional manifest-bound `target_concurrency` integer from 1 to 5; it controls independent target groups executed concurrently inside each shard and defaults to one. The product `worker_count × target_concurrency` must not exceed twenty;
- an optional manifest-bound `concurrency_profile` of `serial` (default) or `parallel-experiment`; the latter is restricted to controlled read-only cohorts and is covered by the canonical digest;
- at most 100 subrequests;
- for each subrequest: exact target repository, registered operation, validated parameters, and batch-scoped identity. V1 derives `request_id` as `<batch_id>-<ordinal>` and `idempotency_key` as `<batch_id>:<ordinal>`; admission performs one exact batch-ID duplicate lookup before leasing.

Validation rules:

- Enforce a strict serialized-size ceiling below GitHub's Issue body limit (proposed maximum 60,000 bytes).
- Reject duplicate request IDs, duplicate idempotency keys, identities not scoped to the batch ID, reused batch IDs, malformed operations, unknown parameters, and digest mismatches.
- V1 is restricted to public target repositories and registered read-only operations such as repository metadata reads. Private target names must not be placed in a public batch Issue.
- Allow repeated targets in a batch, but group all subrequests for the same repository into one indivisible target group and execute them sequentially. Independent target groups may execute concurrently inside a shard up to the manifest-bound `target_concurrency`. Across batches, retain one active mutation reservation per target. This makes repeated-target cohorts measurable without permitting overlap; the 100/minute performance target applies to the distinct-target read-only cohort, while repeated-target acceptance proves serialization and bounded backlog rather than requiring 100/minute.
- Do not put request/response bodies, tokens, raw URLs, or arbitrary target metadata into telemetry or result comments.

### 3. Preserve one queue-state writer

- Keep exactly one serialized writer for batch marker, lease, and label transitions.
- Read-only discovery may be parallelized, but every state transition must revalidate the batch ID, manifest digest, subrequest ID/digest, current status, lease, and target reservation immediately before writing.
- The writer claims the batch and records per-subrequest leases in one bounded batch-state marker.
- The five-request single-Issue path remains supported during migration; single-request and batch envelopes must never be confused or silently converted.

### 4. Dispatch one bounded worker workflow per batch

- The queue scanner dispatches one `gateway-batch-apply.yml` workflow per batch Issue, not one workflow per subrequest.
- Dispatch inputs contain only the batch Issue number, batch ID, manifest digest, and pinned Gateway SHA. The worker fetches and verifies the exact manifest from the Issue; do not pass the full manifest through workflow inputs.
- The batch workflow creates one matrix job per worker shard, with a hard `max-parallel` ceiling of five. The exact shard count is derived from the immutable manifest's `worker_count` (default four). Each shard may execute up to `target_concurrency` independent target groups concurrently; each target group's subrequests remain sequential. The product `worker_count × target_concurrency` is capped at twenty, so a 100-item batch does not imply 100 simultaneous runners.
- Each worker receives an exact target-scoped least-privilege App token and executes only the registered read-only operation.
- Workers do not write Gateway queue state. They emit sanitized, immutable per-subrequest result records bound to the exact batch run, batch digest, request ID, target hash, and operation.
- The finalizer runs even when some matrix jobs fail. It validates every result artifact and publishes one bounded batch result comment containing all subrequest terminal outcomes. Do not create one result comment or one workflow dispatch per subrequest.

### 5. Preserve failure, recovery, and idempotency semantics

- A dispatch response is not success until the exact batch workflow run is read back and correlated to the batch ID, manifest digest, target repository, workflow ID/path, ref, and run ID.
- An ambiguous dispatch is reconciled by exact identity before any retry. Never blindly redispatch an ambiguous batch.
- The finalizer records each subrequest independently: succeeded, failed, deferred, cancelled, or unresolved. One failed subrequest must not erase successful results from other independent targets.
- If the batch workflow is cancelled or the finalizer cannot publish a complete result, retain the batch lease evidence and classify unresolved subrequests as requiring exact reconciliation. Do not infer that an expired lease proves no operation occurred.
- A retry uses a new batch ID and explicit subrequest retry records that preserve the original request IDs and idempotency keys. Never replay a subrequest whose mutation/result is ambiguous.
- Recovery may inspect closed batch receipts, but must not reopen them or change the Gateway dispatch outcome under ADR-0009.

### 6. Keep rate-limit and runner ledgers separate

- The target is 100 logical **read-only** subrequests/minute, not 100 Issue creations/minute or 100 content-generating target mutations/minute.
- Measure REST Core, GraphQL points, secondary points, content-generating operations, runner wait, job execution, queue age, and batch finalization separately.
- A batch cadence of one batch/minute is 60 batch Issues/hour. The expected content-generation budget must include Issue creation, lease/result publication, dispatch, labels, and any target-side writes; the 500/hour ceiling is not a quota allocation or guaranteed allowance.
- Do not claim the design meets 100/minute until the exact batch flow is measured with no secondary-limit pressure, no runner saturation, no hidden backlog growth, and exact per-subrequest reconciliation.
- Write-heavy operations remain on the existing single-request path until separately qualified. Do not claim 100 content-generating mutations/minute.

### 7. Opt-in bounded parallel cohort profile

- The default `serial` profile retains the original single-active-batch behavior.
- The opt-in `parallel-experiment` profile may dispatch up to four batch Issues concurrently, with no more than twenty aggregate target slots, calculated as `worker_count × target_concurrency` per batch.
- Parallel batches must have disjoint target-repository sets. Every dispatching/running batch reserves every target in its immutable manifest until terminal reconciliation; overlapping or mixed-profile work remains queued in FIFO order.
- The queue-state writer remains single-writer. It may authorize multiple independent dispatches in one serialized pass, but an ambiguous dispatch, `manual_review` state, malformed marker, or failed exact read-back blocks further dispatch.
- This profile is for bounded, read-only capacity experiments only. It does not change the production default, enable write-capable batches, or authorize 100 content-generating mutations/minute.

### 8. Migration boundary

- Keep `gateway-request:v1` behavior and existing single-request Issues unchanged.
- Introduce `gateway-batch:v1` as a separate protocol and discovery label.
- Do not mass-rewrite historical Issues or infer batch membership from titles, labels, or comments.
- Roll out read-only batches first. Private targets and write-capable batch operations require a separate privacy and authorization review.

## Consequences

- One durable Issue and one workflow dispatch can represent many logical read-only operations, reducing content-generation overhead while preserving repository-local state.
- The opt-in parallel experiment can overlap up to four disjoint batch Issues while preserving one queue-state writer, per-target reservations, and the twenty-target-slot aggregate ceiling; serial remains the default.
- The batch Issue becomes a bounded parent receipt; subrequest identity and terminal outcomes remain individually observable inside the batch manifest/result record.
- A single writer and per-target exclusion remain mandatory; matrix shards and their bounded in-process executors parallelize only independent target groups.
- The batch workflow, artifact schema, and recovery scanner are more complex. Partial completion and cancellation must be tested before any live capacity claim.
- GitHub Actions runner capacity may still be the limiting resource. A 100-item batch with twenty target slots requires measured per-job latency and runner headroom; it is not automatically 100 operations/minute.

## Validation required before acceptance

1. Contract tests for batch schema, size bounds, duplicate IDs, digest binding, operation allowlist, and public-target restriction.
2. State-machine tests for one writer, per-target exclusion, lease expiry, partial completion, ambiguous dispatch, cancellation, and safe retry.
3. CI end-to-end rehearsal of a 100-subrequest read-only batch, including artifact upload and SHA-256 read-back verification. CI rehearsal is non-capacity evidence.
4. Controlled 10/2 and 20/4 live read-only cohorts with exact subrequest terminal read-back.
5. Controlled 100-logical-subrequest/minute live read-only cohort with p50/p95 runner wait, job duration, queue age, API/resource costs, content-generation count, backlog slope, and zero lost/duplicate/unsafe replay outcomes.
6. Separate write-heavy acceptance bounded by GitHub's content-generation limits.

Until these conditions pass, the existing production defaults and admission/shadow settings remain unchanged.


## Implementation progress (2026-12-27)

- PR #17704 merged the v1 envelope parser/schema, canonical manifest digest, strict read-only operation allowlist, bounded manifest size/count, public-target admission hook, and same-target grouping. It does not enable queue admission.
- PR #17705 merged the validation-only CLI boundary: trusted numeric actor policy, expected manifest digest, and verified public-target inventory. It does not dispatch workers or change production behavior.
- PR #17706 adds the pure batch lifecycle state machine and state-marker serialization. It binds every worker result to the batch digest, exact workflow run, request ID, and worker lease; stores result digests rather than raw target responses; and converts expired leases to `unresolved`, never back to `pending`. Deferred work can be resumed only after the prior exact workflow run is terminal and the retry time has arrived.
- PR #17718 completed the durable batch intake and recovery path, including exact dispatch authorization, target leases, read-only workers, sanitized artifact reconciliation, finalization, and CI upload/read-back rehearsal. The `gateway-batch` admission path is in use for controlled read-only cohorts; production target writes remain outside the batch contract.


### Public installation inventory efficiency

Batch admission obtains the full repository inventory from the authenticated GitHub App installation endpoint, validates pagination against `total_count`, rejects duplicate or conflicting repository identities, and derives the public-only target set from the repository object's `private` and `visibility` fields. A truncated, changing, or inaccessible inventory fails closed. Because this complete inventory is already the authoritative installation and visibility proof, admission does not issue one additional `GET /repos/{owner}/{repo}` per target; that would add up to 100 redundant REST reads to a 100-target batch.


### Durable admission and dispatch intent

The admission decision is idempotent: it validates an open Issue and its actor, verifies the complete public App inventory, reuses exactly one matching trusted state marker, and rejects malformed, mismatched, or duplicate markers. Repository-wide batch-ID uniqueness is checked through a bounded exact GraphQL search; incomplete search results fail closed.

The scheduled recovery scanner discovers candidate envelopes from the authoritative, paginated REST open-Issue collection rather than GitHub Search. Search indexing can lag Issue creation and omit a newly opened batch during the first serialized drain. Recovery scans at most 20 pages of 100 Issues, excludes pull requests, filters the exact `gateway-batch:v1` body marker, and fails closed if pagination is not exhausted. It then verifies the immutable manifest and trusted append-only state comments before attempting admission. GraphQL Search remains limited to the separate exact batch-ID uniqueness check; it is not the recovery inventory.

Before a batch worker workflow is dispatched, the queue writer persists a unique `dispatch_key` and `dispatch_outcome=authorized` in the state marker. The workflow run must then be read back and correlated to that exact key, manifest digest, run ID, and run attempt before any target lease can be created. A dispatch with an uncertain outcome becomes `manual_review`; the queue must not issue a second dispatch merely because the first response was ambiguous.


### Initial execution topology and capacity boundary

The worker topology dispatches one batch at a time from the serialized durable queue. Before workers start, one prepare job correlates the exact workflow run and atomically leases all pending distinct-target groups. The initial 10/2 and 20/4 live cohorts completed with exact terminal reconciliation and no secondary-limit signal; they do not establish 100/minute capacity. The default matrix remains four shards with `target_concurrency=1`. The optional manifest-bound `target_concurrency` (1–5) allows each shard to execute independent target groups concurrently; `worker_count × target_concurrency` remains capped at twenty. PR #17822 implements deterministic sharding, and Issue #18845 adds bounded in-shard execution while keeping each target's subrequests sequential and each worker token scoped only to that shard's repositories. This is an experiment-only scheduling control and does not change production concurrency defaults or weaken per-target exclusion.

Each worker uploads only sanitized per-request evidence and a digest of its raw API result. The finalizer downloads the artifacts, verifies batch/request/target/worker/run identities and canonical digests, records every terminal result, and writes one append-only final state marker. A separate verification job downloads the finalization artifact again and checks its SHA-256 read-back. Missing artifacts, expired leases, uncertain dispatches, or identity mismatches become unresolved/manual-review outcomes and are never replayed automatically.

The first release remains a read-only metadata workload. 100 logical requests/minute is not claimed until controlled live acceptance demonstrates sustained queue drain, exact terminal reconciliation, provider API budgets, runner wait, and no lost/duplicated requests. The single-active-batch rule is intentionally conservative and may need a later measured reservation model before parallel batches are enabled.


### Bounded worker sharding

The 20-target / 4-worker live cohort completed all requests with exact artifact and finalization read-back, but its measured worker window was 93 seconds (about 12.9 logical reads/minute). The first four job start delays were 7, 7, 22, and 42 seconds; later job start times were affected by the intentional matrix throttle. The evidence points to Actions job scheduling and one-job-per-target orchestration—not REST Core—as the immediate bottleneck.

PR #17822 implements the next topology: multiple independent target repositories are distributed deterministically across at most four worker shards. Each shard:
- contains only complete target groups; a repository is never split across workers;
- receives a GitHub App token scoped to exactly the repositories in that shard;
- processes each target group's requests sequentially;
- uploads one immutable, sanitized artifact per target group, preserving the finalizer's existing artifact contract.

The shard builder is deterministic, bounded to 100 target groups, rejects duplicate repository/worker/index/request identities, and fails closed if groups do not belong to one App installation owner. Worker-side validation independently rechecks the shard inventory and exact durable leases. Issue #18845 adds a manifest-bound in-shard target-group executor: independent repositories run concurrently up to five per shard, while every same-repository request sequence remains serial. This is a scheduling optimization, not a capacity claim; a controlled four-batch cohort must verify the reduced runner count, complete artifact read-back, and 100 logical reads/minute before the target can be considered met.




### Runner allocation and in-shard target concurrency

The 2026-12-28 four-batch experiment (#18831–#18834) completed all 100 read-only metadata requests but took 274 seconds end-to-end. Run #52371334398 recorded 30 seconds of prepare runner wait, target-shard waits of 22–85 seconds, and 47 seconds of finalizer runner wait. The 20 matrix target jobs were competing for hosted runners; summed target API time was not the wall-clock bottleneck.

PR #18845 separates runner shard count from target-group concurrency. `worker_count` controls the number of matrix runner jobs; `target_concurrency` controls independent repository groups executed concurrently within each shard. Both are manifest-digest-bound, each is capped at five, and their product is capped at twenty per batch. The parallel-experiment queue also caps aggregate target slots at twenty. Four disjoint 25-target batches can therefore use `worker_count=1,target_concurrency=5` each: four target runners instead of twenty, while preserving twenty concurrent target groups and serial execution within each repository.

Existing manifests omit `target_concurrency` and retain the prior sequential per-shard behavior. Production defaults remain unchanged until exact CI, artifact read-back, and controlled live capacity evidence pass.

### Durable scheduled admission recovery

The scheduled batch queue scan also runs `scripts/recover_gateway_batch_admissions.py` before dispatch, under the same serialized queue-writer concurrency group. This recovers unadmitted batch Issues whose opened/labeled event was coalesced before their durable state marker was written. The recovery step is bounded to five minutes and uses `continue-on-error`: a failed or partial recovery scan does not block already-admitted batches from draining, and any remaining unadmitted Issue stays durable for a later scheduled scan. The separate recovery workflow remains available for explicit manual dispatch but no longer competes as a second scheduled writer.


### Bounded state markers and finalization-only recovery

The 100-target cohort exposed that a single JSON state comment can exceed the 60 KB GitHub Issue comment budget even when every target shard succeeds. The state marker keeps its existing `gateway-batch-state:v1` identity and schema, but large canonical JSON payloads use a bounded `zlib+base64` encoding. The parser remains backward compatible with existing plain-JSON markers, rejects unknown encodings and invalid compressed streams, and caps decompressed payloads at 512 KB. The 60 KB comment limit is unchanged.

The Batch Apply workflow supports a finalization-only mode that downloads the immutable shard artifacts from an explicitly supplied source workflow run ID and attempt. In this mode, prepare and target-shard jobs are skipped; only artifact reconciliation, durable state finalization, report upload, and read-back execute. The finalizer receives the source run identity separately from the recovery workflow's own run identity and continues to validate the batch ID, manifest digest, dispatch run ID/attempt, worker identities, and result digests. This permits recovery from finalizer/reporting failures without replaying target operations.


### Batch admission concurrency scope (2026-12-28)

The Batch Admission workflow may receive events for every new or reopened Issue. Its eligibility check is the exact `gateway-batch:v1` body prefix, so the shared `gateway-inbox-state-reconciliation` concurrency group belongs on the filtered admission job, not the entire workflow. PR #18298 moved the lock to that job. Non-batch Issues no longer enqueue no-op Batch Admission jobs; valid batch Issues still serialize with the same durable queue writer using `queue: max` and `cancel-in-progress: false`. Existing workflow runs queued under the former workflow-level declaration remained in the provider queue and were not cancelled or rewritten.

### Immediate admission wake and clean 100-target evidence (2026-12-28)

PR #18233 moved immediate queue draining inline into the serialized batch-admission workflow. Newly admitted batches no longer require a separate batch-queue workflow hop; scheduled/manual queue recovery remains available and uses the same durable writer lock.

Clean distinct-target batch #18229 completed 100/100 read-only metadata requests with complete telemetry and verified finalization artifact read-back. Admission-to-terminal-readback was 130,259 ms (46.06 logical requests/minute), so the 100/minute end-to-end gate remained unmet. The worker-start-to-readback interval was 64.260 seconds (about 93.37/minute), and admission-to-first-worker-start was 66 seconds.

The first manifest-bound five-worker cohort #18272 then completed 100/100 distinct-target metadata GETs across five shards (20 requests per shard), with zero failures, zero unresolved requests, complete telemetry, and no secondary-rate-limit signal. Its finalization artifact #18024170824 recorded `admitted_at=04:58:34Z`, terminal state read-back at `05:13:17.724Z`, end-to-end elapsed `883724 ms`, observed `6.79 requests/minute`, and `capacity_qualified=false` due to `END_TO_END_RATE_BELOW_100_PER_MINUTE`. Worker-start-to-terminal-readback was `68.864 s` (about `87.13/minute`); the aggregate `39,931 ms` API elapsed is the sum of per-request durations, not wall-clock throughput. The batch issue was created before PR #18298, while old no-op Batch Admission events and runner waits were still in the queue. A second post-fix cohort is required before changing the four-worker default or claiming capacity; omitted `worker_count` continues to use four.
