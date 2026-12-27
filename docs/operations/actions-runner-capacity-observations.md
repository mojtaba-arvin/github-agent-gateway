# GitHub Actions runner capacity observations

This document records timestamp-based observations for GitHub-hosted runner acquisition. It is intentionally separate from GitHub API quota measurements.

## Measurement contract

For each job, calculate:

`runner_wait_seconds = started_at - created_at`

Use the job-level timestamps and runner assignment from the exact workflow run. Keep independent jobs, dependent jobs, and workflow classes separate. Exclude negative intervals caused by rerun/attempt timestamp inconsistencies; do not silently clamp them to zero. A queued job with no runner assignment is a right-censored observation: report its age at the observation time, not as a completed wait duration.

This metric is runner acquisition only when `runner_id` is assigned and the timestamps are valid. Job eligibility/dependency delay must be recorded separately. Do not infer queue wait from whole-workflow duration.

## Repository policy workflow — independent jobs

Seven policy workflow runs were inspected. Three independent jobs (Policy tests, Branch name, Commit messages) yielded 17 valid job-level observations after excluding four negative timestamp intervals from rerun attempts.

| Statistic | Runner wait |
|---|---:|
| p50 (nearest rank) | 8 s |
| p95 (nearest rank) | 76 s |
| Maximum | 76 s |
| Valid observations | 17 |
| Excluded negative intervals | 4 |

The tail came from run #50515140321: Policy tests 13 s (runner 1000318186), Commit messages 48 s (runner 1000318198), Branch name 76 s (runner 1000318208). All three were assigned distinct GitHub-hosted `ubuntu-latest` runners. The small sample and one tail-heavy run do not establish a sustained repository-wide runner shortage.

## Queue worker and Apply workflow — separate classes

| Run | Job | Job created | Runner started | Wait | Runner ID |
|---|---|---|---|---:|---:|
| #50515542307 | discover | 17:10:41Z | 17:11:50Z | 69 s | 1000318312 |
| #50515542307 | continue | 17:12:19Z | 17:13:55Z | 96 s | 1000318395 |
| #50515709320 | execute | 17:12:14Z | 17:12:58Z | 44 s | 1000318362 |

The dependent `continue` job was created after `discover` completed; its 96-second interval is job-level runner wait after eligibility, not dependency wait. These are individual observations, not a statistically sufficient distribution.

## Preview workflow — censored queue observation

Read-only probe Issue #9934 produced preview run #50515592293. At 17:16:50Z, the `preview` job remained queued, with no runner assigned (`runner_id=0`); it had been created at 17:11:07Z. This is a right-censored observation of at least 343 seconds at that observation time. Do not record it as a completed runner-wait sample until it starts or is cancelled. The preview run uses a unique per-issue/per-event concurrency group, so same-group contention is not the explanation. The provider-side cause remains unverified. A separate new PR policy run (#50516188662) also had its three independent jobs queued at 17:16:50Z; those jobs were too new to count as a wait sample.

## Repository Actions backlog snapshot

At 17:18:08Z, the Actions API reported 36 queued workflow runs: 33 created on 2026-12-19 and three old Dec-07 records. The oldest current-day queued workflow was #50515348057 (created 17:08:53Z; age 555s). Its preview job had acquired runner 1000318269 after 78s and completed, but its follow-on `Wake durable Apply queue when idle` job remained queued from 17:10:22Z with no runner assignment at observation time (age 466s). The independent read-only probe #9934 preview job #155869217558 was also still queued from 17:11:07Z (age 422s; `runner_id=0`). This confirms the queue contains both initial preview jobs and follow-on wake jobs; do not treat all queued workflow runs as one job class or assume all 36 are current runnable work.

The PR policy run #50516188662 had completed its three independent checks but its dependent `PR gate` job remained queued from 17:17:24Z (age 44s at the snapshot). Record this as a dependent-job runner-wait observation only after it receives a runner; keep the prerequisite/eligibility boundary explicit.

Subsequent read-back at 17:21:03Z closed two previously censored queue observations:

| Run | Job | Job created | Runner started | Completed wait | Runner ID |
|---|---|---|---|---:|---:|
| #50515348057 | Wake durable Apply queue when idle | 17:10:22Z | 17:20:48Z | 626 s | 1000318523 |
| #50515592293 | preview (Issue #9934) | 17:11:07Z | 17:20:57Z | 590 s | 1000318531 |

Both completed successfully. These long waits are substantially larger than the 17-job Repository policy distribution and demonstrate why preview and wake continuation must be measured as separate workload classes. The subsequent wake job for #9934 was created at 17:21:03Z and was pending with no runner at the same observation; it is a new censored observation, not a completed wait.

A later queue-drain run #50516203981 completed successfully: its `discover` job was created at 17:17:02Z and started at 17:21:00Z (238 s; runner 1000318530); its `continue` job was created at 17:21:12Z and started at 17:21:31Z (19 s; runner 1000318547). This adds a second completed queue-worker sample with sharply different stage waits; keep discovery and continuation stage distributions separate and gather more comparable runs before changing worker topology.

## Decisions and next evidence

- Do not increase global concurrency, add self-hosted runners, or introduce paid execution based on these small samples.
- Continue collecting job-level `created_at`, `started_at`, `runner_id`, workflow class, run ID, and concurrency group across peak and non-peak windows.
- Track queued jobs with no runner as censored age observations; alert on age separately from completed wait percentiles.
- Distinguish job eligibility, hosted runner acquisition, execution duration, and durable queue continuation delay.
- Inspect overlapping workers and exact durable leases before changing queue dispatch. Preserve the Issue Inbox as the source of truth; Actions concurrency remains a wake-up mechanism, not the queue.
- Require at least five comparable completed observations per workload class before selecting a class-specific optimization. A p95 from 17 jobs in one short window is not a production capacity target.

## Evidence

- Policy workflow runs: #50510740470, #50511387759, #50511563686, #50511675844, #50511778311, #50511886332, #50515140321.
- Queue worker: #50515542307.
- Apply: #50515709320.
- Preview: #50515592293; source read-only probe Issue #9934.
- Detailed discussion and follow-up are tracked in Issue #9900.

## Five-run queue-worker sample — 2026-12-20

Five consecutive gateway-inbox-queue.yml runs were measured from exact job timestamps. Queued-to-started wait is reported separately from job execution time; these are queue-worker samples, not target-repository CI samples.

| Queue run | Discover wait | Discover execution | Continue wait | Continue execution | Runner IDs |
|---|---:|---:|---:|---:|---|
| [50578132609](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/50578132609) | 14 s | 18 s | 7 s | 7 s | 1000320779 / 1000320790 |
| [50578305930](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/50578305930) | 6 s | 17 s | 7 s | 8 s | 1000320821 / 1000320828 |
| [50578351772](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/50578351772) | 14 s | 23 s | 6 s | 6 s | 1000320831 / 1000320846 |
| [50578502420](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/50578502420) | 8 s | 18 s | 6 s | 8 s | 1000320861 / 1000320867 |
| [50578750215](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/50578750215) | 6 s | 20 s | 22 s | 14 s | 1000320895 / 1000320898 |

Nearest-rank sample statistics (n=5):

- Discover runner wait: p50 **8 s**, p95 **14 s**.
- Continue runner wait: p50 **7 s**, p95 **22 s**.
- Combined per-run runner wait: p50 **20 s**, p95 **28 s**.
- Discover execution: p50 **18 s**, p95 **23 s**.
- Continue execution: p50 **8 s**, p95 **14 s**.

### Interpretation

These five comparable queue-worker runs do not show a sustained runner-supply bottleneck: the longest combined queued-to-started wait was 28 seconds. This does not invalidate the earlier multi-hour durable-queue age or the separate target-PR runner-wait sample. It narrows the diagnosis: a request waiting hours for an active Apply scan is not explained by the queue worker's current runner allocation latency. Continue to measure scheduled-scan/wake delivery and target-PR CI runner wait as separate populations.

No global concurrency increase, cancel-in-progress change, target-serialization relaxation, or additional runner pool is justified by this sample. Preserve the durable queue, one-request-per-target batch rule, and scheduled recovery scanner while collecting target-CI samples separately.


## Additional censored observation — 2026-12-23 13:11:40Z

PR #13646 introduced a three-job repository-policy run (#51340264264). At 13:11:40Z, all three independent jobs (Policy tests, Branch name, Commit messages) remained `queued`, with no `started_at`, completion timestamp, or runner assignment exposed by the job API. Each job had been created at 13:09:59Z, so each had a right-censored runner-acquisition age of **101 seconds** at the observation time. Do not treat 101 seconds as a completed wait or include it in p50/p95 until the jobs start (or are cancelled). The observation is separate from queue-worker and target-CI classes; it demonstrates that even lightweight repository-policy checks can be held in the Actions queue during a burst. Exact run: [#51340264264](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/51340264264).


## Durable batch #17846 — separate API time from end-to-end throughput (2026-12-27)

Batch [#17846](https://github.com/mojtaba-arvin/github-agent-gateway/issues/17846) completed all 100 read-only metadata requests: 100 succeeded, 0 failed, 0 unresolved, 100 REST Core GETs, and no secondary-rate-limit signal. The finalization-only recovery reused the exact original four shard artifacts; it did not replay target operations.

The original finalization artifact reported 38,485 ms of aggregate per-request HTTP time. That value is a sum of request durations, **not** wall-clock throughput. Durable admission was recorded at 12:07:19Z and the trusted terminal state write/read-back occurred at approximately 15:56:28Z: about 13,749 seconds end to end, or approximately **0.44 logical requests/minute**. Therefore this batch is exact success/reconciliation evidence, but it does not qualify the 100/minute end-to-end acceptance in ADR-0010.

The old report's `capacity_qualified: true` represented telemetry completeness plus successful outcomes, not the admission-to-terminal-readback rate. The semantics defect and the finalization-only artifact-verification condition are tracked in [#18058](https://github.com/mojtaba-arvin/github-agent-gateway/issues/18058). The corrected report schema separates aggregate API elapsed time, terminal-state read-back time, end-to-end elapsed time, observed logical requests/minute, and actual capacity qualification.

Do not use the 38,485 ms API aggregate or the 100/100 terminal count alone as a 100/minute claim. Keep the 100/minute acceptance open until a fresh controlled read-only cohort meets the full admission-to-readback window with exact terminal reconciliation, no hidden backlog growth, and runner/API limits measured separately.


## Batch Apply runner-wait observations — 2026-12-27

These two runs provide exact per-job runner acquisition evidence for the 100-subrequest capacity cohorts. Admission-to-worker-start includes durable queue/target-reservation time and must not be mislabeled as hosted-runner wait.

### 100 distinct targets — batch #18110, run #52145873555, attempt 1

| Job | Created → started wait | Execution | Runner ID | Conclusion |
|---|---:|---:|---:|---|
| Correlate exact run and lease target matrix | 8 s | 10 s | 1000458545 | success |
| Read target shard 2 | 9 s | 20 s | 1000458556 | success |
| Read target shard 3 | 15 s | 24 s | 1000458561 | success |
| Read target shard 1 | 29 s | 22 s | 1000458565 | success |
| Read target shard 4 | 41 s | 27 s | 1000458564 | success |
| Reconcile artifacts and freeze batch outcome | 20 s | 12 s | 1000458603 | success |
| Read back finalization artifact | 17 s | 7 s | 1000458621 | failure (verifier import-path defect; later read-back succeeded on attempt 2 without target replay) |

The four shard jobs did not start together; their staggered starts stretched the target execution window. The admission-to-first-worker-start delay was 910 seconds, primarily associated with overlapping target reservations, not the runner wait of the first job.

### Repeated targets — batch #18156, run #52152670705, attempt 1

| Job | Created → started wait | Execution | Runner ID | Conclusion |
|---|---:|---:|---:|---|
| Correlate exact run and lease target matrix | 8 s | 9 s | 1000459699 | success |
| Read target shard 2 | 7 s | 25 s | 1000459705 | success |
| Read target shard 4 | 6 s | 16 s | 1000459706 | success |
| Read target shard 3 | 6 s | 18 s | 1000459707 | success |
| Read target shard 1 | 8 s | 27 s | 1000459708 | success |
| Reconcile artifacts and freeze batch outcome | 7 s | 12 s | 1000459716 | success |
| Read back finalization artifact | 8 s | 6 s | 1000459721 | success |

All four target shards started within 2 seconds, and all jobs had 6–8 seconds of runner wait. The finalization artifact records terminal state read-back at 18:31:01.672Z; the later artifact read-back job independently verified the persisted report.

### Interpretation

The same four-worker matrix can start promptly and reach a 100/minute worker-start-to-terminal-readback rate when runners are available (the repeated-target sample). Under the distinct-target sample, shard starts were staggered by up to 41 seconds and the worker path took 106.709 seconds. The 509–910 second admission-to-worker-start delays are a separate queue/target-reservation dimension. Do not combine these values into a single runner-wait percentile, and do not increase the shard cap until a clean non-overlapping distinct-target cohort establishes the runner and queue behavior.
