# Gateway throughput tuning playbook

This playbook defines a safe, evidence-led way to increase queue throughput. It is not a production capacity authorization.

## Current controls

The queue exposes two bounded workflow-dispatch inputs:

| Control | Supported range | Current default | Meaning |
| --- | ---: | ---: | --- |
| `queue_max_batch` | 1–100 | 5 | Maximum independent target requests selected by one scan |
| `dispatch_max_workers` | 1–20 | 1 | Concurrent workflow-dispatch API calls |

The scheduled queue workflow explicitly pins both defaults to 5 and 1. Manual values are carried forward by the serialized queue continuation. The upper bounds are validation ceilings, not recommended operating values.

## Safety envelope

- Keep one serialized writer for queue marker, lease, and label transitions. Issue markers are durable state; labels are only a discovery index.
- Keep one active mutation per target repository. More parallelism is allowed only across independent targets.
- Use `queue: max` on workflows sharing the state-reconciliation mutex so a newer scheduled run cannot replace a pending recovery/scan run; `cancel-in-progress: false` still permits only one active writer. This bounded Actions queue is only a single-writer mutex, not the durable queue: Issue markers and the recovery scanner remain authoritative and must recover any trigger outside the platform's pending-run bound.
- A workflow-dispatch response is not target success. Require exact request/run correlation and terminal read-back.
- Never replay an ambiguous dispatch or mutation based only on an expired lease.
- Keep REST Core, Search, GraphQL Points, Upload, and secondary-limit evidence separate. Respect provider retry-after/reset signals and cooldowns.
- Do not infer more runner capacity from a higher dispatch worker count.

## Staged tuning sequence

1. **Baseline:** capture at least five comparable observations for each workload class. Record scan duration, discovery/selection time, queue age, API calls by credential/resource family, dispatch acceptance, runner wait, Apply execution, target-CI wait, and terminal reconciliation separately.
2. **First controlled profile:** for a disposable, read-only cohort only, start at batch 10 and dispatch workers 2. Retain the normal scheduled defaults.
3. **Second controlled profile:** consider batch 20 and workers 4 only after the first profile shows no queue-state races, duplicate/lost requests, same-target overlap, ambiguous replay, rate-limit pressure, or runner saturation.
4. **Reduce demand:** remove repeated reads and no-op writes, reuse already-read Issue/label/comment data, keep GraphQL response bounds and REST pagination fallback, and use conditional requests only where semantics are safe.
5. **Shorten writer hold time:** parallelize read-only discovery if needed, but revalidate immutable request identity, digest, status, lease, and target reservation immediately before each state transition. The queue state writer remains single-writer.
6. **Runner tuning:** measure queue-discover, Apply, and target-CI runner wait independently. Reduce redundant workflow hops before raising concurrency; derive any further increase from actual runner inventory and observed provider budgets.

## Rollback

Return manual values to batch 5 / workers 1. Do not change scheduled defaults as a rollback shortcut. If any marker/lease inconsistency, duplicate dispatch, same-target overlap, unexpected 403, secondary-limit response, or unexplained backlog growth appears, stop the elevated cohort and reconcile exact request IDs before retrying anything.

## Hot-path API demand

The ordinary `active_queue` scan no longer performs the three report-only Actions inventory reads (queue workflow runs, recovery workflow runs, and repository-wide queued runs). Those observations do not authorize Apply or change queue admission; they are retained in the dedicated `inventory_only`, recovery, and other non-hot-path scans. This removes diagnostic API demand from every five-minute queue continuation without weakening the durable queue, stale-run recovery, or exact target lifecycle checks.

The report explicitly marks this inventory as not sampled on the active-queue hot path rather than presenting it as an unavailable API or as zero queued runs.

## Evidence classification

- Unit tests and CI rehearsal prove deterministic behavior and artifact upload/read-back only. They are **not** live capacity evidence.
- A 100-request synthetic selector test is not a live GitHub API / Actions benchmark.
- A live 100/minute claim requires a bounded controlled cohort with exact request/run/job IDs, accepted/deferred counts, queue-age and end-to-end latency distributions, per-resource API demand, runner wait, target terminal outcomes, backlog slope, and no-loss/no-duplicate reconciliation.
- Keep the 100-distinct-target and repeated-target cohorts separate. The latter is expected to drain more slowly because same-target writes remain serialized.
- Do not create an uncontrolled public fixture portfolio or mutate real user repositories to manufacture load.

## Request rate versus write rate

A durable ingress rate of 100 requests/minute is not equivalent to 100 content-generating GitHub API operations/minute. Each logical request can require multiple provider calls and may have different resource buckets. Capacity claims must state which rate is measured and include the downstream operation mix.


## Batch API usage evidence

Each Batch target executor writes a sanitized schema-v4 API usage snapshot for every logical subrequest. The immutable target artifact binds the snapshot digest to the subrequest result digest; the finalizer verifies that binding and aggregates request counts, observed cost units, elapsed time, and latest per-resource rate-limit snapshots into the finalization report. Missing or malformed usage telemetry does not rewrite a successful read outcome, but it is counted as missing and makes the batch ineligible as capacity evidence. Capacity qualification additionally requires every logical subrequest to have a successful terminal result.

The telemetry allowlist excludes repository names, URLs, request/response bodies, tokens, and raw headers. The finalization report is uploaded and read back with an exact SHA-256 check.

## Batch worker concurrency

The Batch Apply matrix retains **four runner shards by default**. The immutable `gateway-batch:v1` manifest accepts optional `worker_count` (matrix shard count, integer 1–5; default four) and `target_concurrency` (independent target groups executed concurrently inside each shard, integer 1–5; default one). Both fields are covered by the canonical manifest digest, and their product must not exceed twenty. Same-target requests remain sequential inside one target group; independent groups may run concurrently within a shard. Each shard token remains scoped to its exact repository set. The first five-worker cohort #18272 completed all 100 read-only requests but failed the end-to-end capacity gate; the later 4-batch cohort #18831–#18834 completed 100/100 but took 274 seconds (21.9/minute) and had two finalization artifact read-back failures. The 100/minute target remains open. Never infer capacity from the GitHub-hosted plan's theoretical maximum.

## Provider content-generation boundary

GitHub's published secondary-rate-limit guidance generally caps content-generating requests at 80/minute and 500/hour, including actions through the web UI, REST API, and GraphQL API. One Issue per logical request therefore cannot sustain 100 distinct Issues/minute (6,000 Issue creations/hour), even before Gateway marker writes, workflow dispatches, or target-side content creation. Increasing `queue_max_batch` or `dispatch_max_workers` does not remove this provider boundary.

The 10/2 and 20/4 profiles above are bounded tuning steps for the existing single-request queue; they are not evidence that the one-Issue-per-request architecture can reach 100 logical requests/minute. ADR-0010's repository-local `gateway-batch:v1` envelope is implemented: one durable Issue and one bounded batch workflow represent many read-only subrequests, with per-subrequest identity and results, a single queue-state writer, and sequential execution within each same-target worker group.

The batch workflow and recovery path are operational, but the live end-to-end 100/minute acceptance remains unmet:
- keep the single-request path and production defaults unchanged;
- do not claim 100 logical requests/minute;
- do not claim 100 content-generating target mutations/minute;
- restrict the batch target to read-only logical subrequests and measure write-heavy workloads separately.

Reference: [ADR-0010 — Durable batch envelopes](../architecture/decisions/ADR-0010-durable-batch-envelopes.md) and [GitHub secondary rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api).


## 2026-12-27 post-merge operating note

The post-merge evidence for PR #17685 is recorded in [the API usage baseline report](api-usage-baseline-report.md#post-merge-active-queue-observations--pr-17685-2026-12-27). Active-queue scan API calls and scan elapsed time fell materially, while the two scheduled samples kept oldest queued age at 0–30 seconds. Queue-continuation samples still experienced 150–200 seconds of hosted-runner wait; treat that as a separate runner-capacity signal, not queue-scan execution time. Production defaults remain batch=5 / workers=1, and no 100/minute capacity claim is made.


## Live batch capacity evidence — 2026-12-27/28

Four 100-subrequest cohorts now have verified finalization artifacts. All are read-only metadata GET workloads; none is evidence for content-generating writes.

| Batch | Target pattern | Terminal outcomes | Admission → terminal state read-back | Observed end-to-end rate | Worker start → terminal state read-back | API elapsed (sum) |
|---|---|---:|---:|---:|---:|---:|
| [#18110](https://github.com/mojtaba-arvin/github-agent-gateway/issues/18110), [run #52145873555](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52145873555) | 100 distinct repositories | 100/100 succeeded; 0 failed; 0 unresolved | 1,016,709 ms | 5.9/min | 106.709 s (56.2/min) | 42,094 ms |
| [#18156](https://github.com/mojtaba-arvin/github-agent-gateway/issues/18156), [run #52152670705](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52152670705) | 10 repositories × 10 reads | 100/100 succeeded; 0 failed; 0 unresolved | 568,672 ms | 10.55/min | 59.672 s (100.55/min) | 37,542 ms |
| [#18229](https://github.com/mojtaba-arvin/github-agent-gateway/issues/18229), [run #52176134036](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52176134036) | 100 distinct repositories, no active overlapping batch | 100/100 succeeded; 0 failed; 0 unresolved | 130,259 ms | 46.06/min | 64.260 s (93.37/min) | 43,738 ms |
| [#18272](https://github.com/mojtaba-arvin/github-agent-gateway/issues/18272), [run #52229590918](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52229590918) | 100 distinct repositories, manifest-bound five workers | 100/100 succeeded; 0 failed; 0 unresolved | 883,724 ms | 6.79/min | 68.864 s (87.13/min) | 39,931 ms |

All three reports have complete per-subrequest API telemetry and no secondary-rate-limit signal. The API elapsed value is the sum of HTTP request durations, not wall-clock throughput. The distinct-target artifact was read back successfully on run attempt 2; that verification reused the existing artifact and did not replay target reads.

### Queue and runner decomposition

- The distinct-target batch was admitted at 17:19:22Z; its first worker job started at 17:34:32Z (910 s admission-to-worker-start). The four shard jobs were created together but started 9, 15, 29, and 41 seconds after creation. The finalizer waited 20 seconds for a runner. This manifest overlapped the repeated-target portfolio (including mojtaba-arvin/video-service), so the long admission delay includes intentional same-target serialization.
- The fifth repeated-target cohort was admitted at 18:21:33Z; its first worker job started at 18:30:02Z (509 s admission-to-worker-start). Its four shards started within 2 seconds of one another, with 6–8 seconds of runner wait; the finalizer waited 7 seconds. Its worker path reached approximately 100.55 reads/minute, but the end-to-end rate was only 10.55/minute because the batch waited behind overlapping work.

The 100/minute acceptance is an **end-to-end admission-to-terminal-readback** gate. The repeated-target worker-only rate does not qualify the system, and the first manifest-bound five-worker distinct-target cohort #18272 also failed the end-to-end gate. It completed all 100 target reads, but its 14m43.724s admission-to-readback interval was dominated by pre-fix queue contention and runner/finalizer waits. The job-level concurrency correction is merged; a second post-fix cohort is required before deciding whether worker topology or finalization needs further changes. The four-worker production default remains unchanged.

### Next controlled measurement

PR #18298 is merged. The first five-worker cohort #18272 completed 100/100 reads but failed the end-to-end gate at 6.79/minute. The later post-fix four-batch cohort #18831–#18834 completed 100/100 reads in 274 seconds (21.9/minute); two of its four Apply runs failed only at finalization artifact read-back. The job timestamps show runner scheduling dominated the wall-clock window. Issue #18845 adds bounded in-shard target concurrency to reduce matrix runner allocations while preserving the twenty-target-slot ceiling and per-target serialization. The next controlled cohort must use four disjoint 25-target batches with `worker_count=1,target_concurrency=5` per batch, verify all artifact read-backs, and record admission time, queue/lease wait, each job's created/started/completed timestamps and runner ID, terminal state read-back, API telemetry, backlog slope, and exact finalization-artifact digest. Compare end-to-end admission-to-terminal-readback, not worker-only throughput. Keep the 100/minute claim open until the full end-to-end window passes with no hidden backlog growth or unresolved requests.


## Batch admission lock scope — 2026-12-28

The Batch Admission workflow receives repository-wide `issues: opened/reopened` events, but only issues whose body starts with `gateway-batch:v1` are eligible. PR [#18298](https://github.com/mojtaba-arvin/github-agent-gateway/pull/18298) moved the writer concurrency group to the filtered `admit` job rather than the whole workflow. Ordinary Gateway request Issues now skip before acquiring `gateway-inbox-state-reconciliation`; actual batch Issues still share the same single-writer group, FIFO queue, and non-cancelling `queue: max` behavior. This removes future no-op admission runs without bypassing or weakening queue-state serialization.

The change is forward-looking: runs already queued under the previous workflow-level concurrency declaration were not rewritten or cancelled and had to drain normally.

### Observed queue wait while the fix is pending

- Queue-drain run #52227682486 was created at 04:55:39Z; its runner log began at 05:03:27Z, a 468-second runner wait, followed by about 15 seconds of execution. This is a completed queue-scan sample, not target-worker time.
- Ordinary GH-005 request #18271 generated no-op Batch Admission run #52227963013 at 04:58:10Z under the old workflow-level lock; it completed `skipped` at 05:10:47Z. A second ordinary request #18273 generated no-op run #52228024223, which completed at 05:11:30Z. Both runs performed no batch admission work but occupied the old serialized workflow queue.
- Five-worker batch #18272 was created at 04:58:34Z and terminally read back at 05:13:17.724Z. Its end-to-end interval was 883,724 ms (14m43.724s), or 6.79 requests/minute. The finalization artifact explicitly sets `capacity_qualified=false` with `END_TO_END_RATE_BELOW_100_PER_MINUTE`.


## 2026-12-28 clean distinct-target batch and immediate-wake optimization

Batch [#18229](https://github.com/mojtaba-arvin/github-agent-gateway/issues/18229) completed 100/100 read-only metadata requests with complete telemetry and verified finalization artifact #18002307071. Admission-to-terminal-readback was 130,259 ms, or **46.06 logical requests/minute**; capacity qualification remained false. The first worker started 66 seconds after admission; worker-start-to-readback was 64.260 seconds (about 93.37/minute). The earlier 100-distinct cohort's 910-second delay was primarily same-target overlap; this clean cohort had no active overlapping batch reservation.

PR [#18233](https://github.com/mojtaba-arvin/github-agent-gateway/pull/18233) moved immediate queue draining inline into the serialized batch-admission workflow. PR [#18298](https://github.com/mojtaba-arvin/github-agent-gateway/pull/18298) then moved Batch Admission serialization to the filtered job, preventing ordinary Issue events from occupying the batch writer lock. The first five-worker cohort #18272 and the later four-batch cohort #18831–#18834 both failed the end-to-end 100/minute gate. Issue #18845 addresses the measured runner-allocation bottleneck by allowing bounded in-shard target concurrency. Keep the four-shard / target_concurrency=1 default until the next exact-head controlled cohort passes; record exact worker creation/start/completion, runner IDs, admission-to-terminal-readback, API telemetry, backlog slope, and artifact digest. Do not claim capacity from worker-only timing.


## 2026-12-28 post-fix batch capacity refresh

The two clean post-PR-18298 five-worker cohorts are now terminal and their finalization artifacts were independently downloaded and inspected:

| Batch | Target pattern | Terminal outcomes | Admission → terminal state read-back | Observed end-to-end rate | Worker start → terminal read-back | API elapsed (sum) |
|---|---|---:|---:|---:|---:|---:|
| [#18375](https://github.com/mojtaba-arvin/github-agent-gateway/issues/18375), [run #52242144230](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52242144230) | 100 distinct existing public repositories | 100/100 succeeded; 0 failed; 0 unresolved | 169,965 ms | 35.3/min | 37.965 s | 42,101 ms |
| [#18380](https://github.com/mojtaba-arvin/github-agent-gateway/issues/18380), [run #52242729987](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52242729987) | 10 existing public repositories × 10 metadata reads | 100/100 succeeded; 0 failed; 0 unresolved | 119,665 ms | 50.14/min | approximately 38.1 s | 38,703 ms |

Both reports record complete per-subrequest telemetry and no secondary-rate-limit signal. Their API elapsed values are sums of per-request HTTP durations, not wall-clock throughput. The repeated-target finalization artifact is #18027468799; its SHA-bound read-back and all five shard jobs passed. Neither cohort qualifies the 100/minute end-to-end gate. The worker-only interval is not a substitute for admission-to-terminal-state timing.

The 100-distinct cohort's first worker shard waited 23 seconds after the Apply workflow was created; its admission job waited 91 seconds for a hosted runner. In the repeated-target cohort, the batch was admitted at 06:49:53Z, the Apply run was created at 06:50:35Z, the first shard runner began at approximately 06:51:14Z, and terminal state was read back at 06:51:52.665Z. Runner scheduling and the multi-job workflow topology remain material parts of the end-to-end window.

### Finalization artifact read-back regression and repair

Issue [#18629](https://github.com/mojtaba-arvin/github-agent-gateway/issues/18629) and PR [#18630](https://github.com/mojtaba-arvin/github-agent-gateway/pull/18630) moved finalization-artifact verification into the existing finalizer job to avoid a second runner allocation. The 2026-12-28 four-batch experiment exposed a same-job artifact-visibility race:

- Run [#52371334398](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52371334398) uploaded artifact #18080614070, then the immediate same-job download returned `No artifacts found for ID`.
- Run [#52371339853](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52371339853) uploaded artifact #18081102965, then the immediate same-job download returned `Artifact not found for name`.
- All five target shards in each run succeeded, and both durable batch markers were later read back as 25/25 succeeded, 0 failed, and 0 unresolved. The workflow nevertheless failed before the verified-completion queue wake.

Regression repair is tracked by [#18837](https://github.com/mojtaba-arvin/github-agent-gateway/issues/18837). The finalizer now uses the upload action's exact `artifact-id` output, downloads the artifact ZIP through the fixed GitHub API endpoint with six bounded exponential-backoff attempts, and verifies the downloaded report against the exact report SHA before queue wake. A missing artifact, invalid archive, or digest mismatch remains fail-closed. This preserves the single-runner topology without treating an upload response as read-back evidence.

The repair remains pending exact-head CI and a controlled read-only artifact read-back run. The retry delay is bounded; it is not counted as target API execution time.

The latest cohorts establish safe completion of 100 read-only logical requests per batch, not a sustained 100/minute service rate. Keep production admission disabled/fail-closed, retain four workers as the default and five as an explicit experiment, and do not infer write-heavy capacity from these metadata-read cohorts.

### Runner-allocation reduction — Issue #18845

The 2026-12-28 four-batch cohort used 20 matrix target jobs (five per batch). The exact job timeline shows runner wait dominating the 274-second wall-clock window: the first inspected run had a 30-second prepare wait, 22–85-second waits across five target jobs, and a 47-second finalizer wait. This is not a REST Core bottleneck.

Issue [#18845](https://github.com/mojtaba-arvin/github-agent-gateway/issues/18845) adds manifest-bound `target_concurrency`. `worker_count` now controls runner shard count; `target_concurrency` controls independent repository groups executed concurrently inside each shard. Each value is 1–5 and their product is capped at twenty per batch; the parallel-experiment queue also caps aggregate target slots at twenty. A four-batch 100-target cohort can use `worker_count=1,target_concurrency=5` per batch, reducing target runner jobs from twenty to four while preserving twenty concurrent target groups. Requests for the same repository remain sequential.

The default remains four shards and `target_concurrency=1`. The new topology is experimental until the exact-head CI gate and a controlled four-batch live cohort verify per-target order, no lost/duplicated results, finalization artifact read-back, runner wait, backlog slope, and the 100/minute end-to-end threshold. No production admission setting changes are implied.

### Four-batch parallel experiment — 2026-12-28

Four disjoint batch Issues (#18831–#18834) carried 25 read-only metadata requests each with five workers per batch. Their durable state markers record 100/100 subrequests succeeded, 0 failed, and 0 unresolved. The first admission was 19:42:16Z and the latest terminal state read-back was 19:46:50Z: 274 seconds for 100 logical reads, or approximately 21.9 logical requests/minute across the aggregate cohort.

Two of the four Apply workflow runs succeeded end-to-end; the other two failed only at finalization-artifact read-back as described above. Therefore this is useful parallel-execution evidence, but not a fully qualified capacity sample and not a 100/minute pass. No production admission setting was changed.


## 2026-12-28 post-finalizer 100-distinct cohort

The post-PR-18630 100-distinct-target cohort is recorded in [batch Issue #18821](https://github.com/mojtaba-arvin/github-agent-gateway/issues/18821), [Apply run #52365406180](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52365406180), and finalization artifact `18078927386`.

| Measure | Observed |
| --- | ---: |
| Logical requests / unique targets | 100 / 100 |
| Manifest workers | 5 |
| Terminal outcomes | 100 succeeded, 0 failed, 0 unresolved |
| Admission → terminal state read-back | 106.758 s |
| Observed end-to-end rate | 56.2 logical requests/minute |
| Sum of per-request HTTP elapsed time | 45.270 s (not wall-clock) |
| Usage telemetry | 100/100 snapshots; complete |
| REST Core secondary-limit observations | 0 |
| Core remaining in sampled installation token | 12,026 / 12,300 |

The finalizer reported `capacity_qualified=false` with the sole reason `END_TO_END_RATE_BELOW_100_PER_MINUTE`. The run improved on the pre-PR-18630 100-distinct cohort but does not meet the 100/minute acceptance. No target writes occurred; the 100 repositories were reused from the previously validated public read-only portfolio.

### Bounded parallel experiment profile

The manifest now supports an optional digest-bound `concurrency_profile`. `serial` remains the default. The opt-in `parallel-experiment` profile permits at most four concurrent batch Issues, disjoint target sets, and twenty aggregate target slots (`worker_count × target_concurrency`; no more than five per batch runner shard). The queue-state writer remains serialized, ambiguous/manual-review states fail closed, and all target reservations remain held through terminal reconciliation. This is a controlled read-only experiment, not a production concurrency default.

The next capacity cohort should split the validated 100 distinct targets into four disjoint 25-request batches and admit them in one serialized queue pass. Measure aggregate admission-to-latest-terminal-read-back throughput and runner wait across all four exact workflow runs; do not infer capacity from per-batch rates or from the theoretical runner limit.

## 2026-12-29 single-envelope 100-read cohort

The follow-up to the four-envelope cohort used one durable 100-subrequest envelope with four workers, five target groups per worker, and the bounded 20-slot parallel-experiment profile. It reused the same 100 distinct public repositories, with fresh request and idempotency identities and read-only metadata operations.

- Batch Issue #18878; Apply run #52442439556.
- 100/100 logical requests succeeded; zero failed or unresolved.
- All four shard artifacts and the finalization artifact passed exact persisted-artifact ID and SHA-256 read-back.
- REST Core telemetry was complete: 100 GET requests, 48,172 ms summed HTTP elapsed, and no secondary-rate-limit signal.
- End-to-end request-to-terminal-read-back was 254,686 ms, or 23.56 logical reads/minute. The 100/minute gate did not pass.

The stage timestamps show the dominant delay was orchestration scheduling rather than target API latency:

| Stage | UTC timestamp / duration |
|---|---:|
| Durable batch Issue creation | 03:35:00 |
| Admission job runner start | 03:37:29 (149 s after request creation) |
| Durable admission/state read-back | 03:37:35 |
| Apply workflow start | 03:38:04 |
| Correlation job | 03:38:04.629–03:38:14.094 |
| Worker shard 1 start | 03:38:23.693 |
| Worker shard 2 start | 03:38:24.462 |
| Worker shard 3 start | 03:38:26.188 |
| Worker shard 4 start | 03:38:40.151 |
| Last shard artifact upload | 03:38:54.336 |
| Terminal finalization-state read-back | 03:39:14.686 |

The admission runner wait and the 16.458-second worker start skew dominate the measured window. Increasing target concurrency or changing production defaults is not justified by this evidence. Keep the 100/minute acceptance open and preserve the existing no-loss, exact-run, single-writer, lease, and artifact-read-back invariants.

Issue #18889 adds privacy-safe stage timing to the finalization artifact so future cohorts can report exact admission, Apply workflow, worker-shard, and finalizer wait/duration fields without exposing repository identities or request payloads.


## Post-PR #19594 100-target read-only cohort — 2026-12-30

The four disjoint batch envelopes #19596–#19599 completed a 100-distinct-target read-only cohort after PR #19594. Each envelope contained 25 unique repository metadata reads and used `worker_count=1`, `target_concurrency=5`, and `parallel-experiment`; the aggregate target-slot ceiling was 20.

| Batch Issue | Admission (UTC) | Finalized (UTC) | Subrequests | Result |
| --- | --- | --- | ---: | --- |
| #19596 | 09:42:47 | 09:45:18 | 25 | 25 succeeded |
| #19597 | 09:42:49 | 09:45:16 | 25 | 25 succeeded |
| #19598 | 09:42:50 | 09:45:35 | 25 | 25 succeeded |
| #19599 | 09:42:52 | 09:45:36 | 25 | 25 succeeded |

The serialized admission run #52723618436 authorized all four batches within six seconds. All 100 request IDs and targets were unique; all 100 subrequests reached `succeeded`; no failed, deferred, or unresolved results remained. Finalization artifacts were uploaded and read back by exact digest. The cohort recorded no secondary-limit signal and no same-target overlap. The first admission-to-last-terminal-readback window was 170.670 seconds, equivalent to **35.16 logical requests/minute**.

This confirms the batch correctness and twenty-slot safety envelope, but it does **not** meet the 100 logical requests/minute end-to-end acceptance. Runner scheduling and workflow-stage delay still dominate the admission-to-terminal window; worker-only throughput must not be substituted for the end-to-end metric. Keep the production defaults, required checks, and fail-closed admission policy unchanged.

The next capacity path requires a live alternate hosted CI/provider proof. CircleCI remains a documentation-qualified candidate, but no connected CircleCI project/organization or protected credential binding is available in this execution context. No provider dispatch or exact-SHA result read-back can be claimed until that connection exists. Do not create a large production fixture portfolio or repeat the same GitHub-hosted cohort as a substitute for provider capacity.


## 2026-12-31 post-PR #18849 in-shard target-concurrency cohort

Four fresh, disjoint `gateway-batch:v1` envelopes reused the 100 previously inventoried public repositories. A fresh complete App-installation inventory verified all 100 targets were still present and public before the batch Issues were created. Each envelope contained 25 unique `rest.repository.metadata.get` requests and used `worker_count=1`, `target_concurrency=5`, and `concurrency_profile=parallel-experiment`. No target writes were performed.

| Batch Issue | Apply run | Admission (UTC) | Terminal read-back (UTC) | Requests | End-to-end | Per-batch rate | Finalization artifact |
| --- | --- | --- | --- | ---: | ---: | ---: | --- |
| [#19967](https://github.com/mojtaba-arvin/github-agent-gateway/issues/19967) | [#52973900623](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52973900623) | 13:28:54 | 13:35:00.177 | 25/25 succeeded | 366.177 s | 4.10/min | [#18334450061](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52973900623/artifacts/18334450061) |
| [#19968](https://github.com/mojtaba-arvin/github-agent-gateway/issues/19968) | [#52973904852](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52973904852) | 13:28:57 | 13:34:59.031 | 25/25 succeeded | 362.031 s | 4.14/min | [#18332728800](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52973904852/artifacts/18332728800) |
| [#19969](https://github.com/mojtaba-arvin/github-agent-gateway/issues/19969) | [#52973909613](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52973909613) | 13:29:00 | 13:34:50.637 | 25/25 succeeded | 350.637 s | 4.28/min | [#18334235243](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52973909613/artifacts/18334235243) |
| [#19970](https://github.com/mojtaba-arvin/github-agent-gateway/issues/19970) | [#52973913627](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52973913627) | 13:29:02 | 13:34:48.931 | 25/25 succeeded | 346.931 s | 4.32/min | [#18333801612](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52973913627/artifacts/18333801612) |

**Aggregate result:** 100/100 distinct targets succeeded; 0 failed, 0 unresolved, 100/100 API-usage snapshots present, and no secondary-rate-limit signal. All four shard artifacts and all four finalization artifacts were downloaded by exact artifact ID; the SHA-256 of each downloaded ZIP matched the GitHub artifact metadata digest (8/8 exact matches). The finalization jobs also passed their in-workflow exact artifact-ID read-back checks. The aggregate target backlog returned from 100 pending subrequests to zero terminally unresolved subrequests.

The first admission was 13:28:54Z and the latest terminal-state read-back was 13:35:00.177Z: **366.177 seconds (6m 6.177s), or 16.39 logical reads/minute**. This fails the 60-second / 100-per-minute acceptance gate. The worker-only interval from the first shard start (13:34:23Z) to the last terminal read-back was 37.177 seconds; that is not the end-to-end admission metric and must not be substituted for it. Summed per-request HTTP elapsed time was 43.051 seconds across 100 GETs; this is cumulative API time, not wall-clock throughput.

### Runner and queue decomposition

- Shared admission run [#52973218215](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52973218215) was created at 13:28:57Z; its job started at 13:33:09Z and completed at 13:33:49Z. Runner ID `1000507102` waited **252 seconds** before the 40-second admission job ran.
- Four Apply preparation jobs used runner IDs `1000507136`, `1000507141`, `1000507137`, and `1000507138`; their runner waits were 20 seconds each.
- The four target shard jobs used runner IDs `1000507148`, `1000507151`, `1000507149`, and `1000507150`. Their runner waits were 43, 53, 39, and 43 seconds; actual shard durations were 13, 12, 11, and 10 seconds. Each batch used exactly one matrix target runner, and each shard executed its five independent target groups within the manifest-bound concurrency.
- Finalizer runner waits after worker completion were 15, 7, 8, and 3 seconds. All four finalization jobs completed and verified their persisted report by exact artifact ID and SHA-256.

The evidence confirms the in-shard concurrency implementation and batch correctness: target execution is fast once runners start, all identities and results reconcile, and no API secondary-limit pressure was observed. The end-to-end bottleneck is hosted-runner scheduling, especially the 252-second admission wait and 39–53-second worker waits. The aggregate 100/minute criterion remains **not qualified**. Keep production admission, shadow decisions, scheduled defaults, and concurrency/reservation defaults unchanged.

This is one controlled cohort, not five independent baseline observations. Existing #9898 remains the owner of comparable API/runner baseline populations, and #13643 remains the owner of the live 100/minute acceptance and alternate-provider proof. No duplicate issue was created. GitHub Actions remains canonical; the documented CircleCI candidate is not connected or enabled in this execution context.
