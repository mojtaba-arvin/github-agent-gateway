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

The Batch Apply matrix is capped at four concurrent target workers for the next controlled read-only profile in #17702 (20 logical subrequests / 4 workers), after the 10/2 cohort completed 10/10 with complete API telemetry and no secondary-limit signal. This is a test ceiling, not a capacity claim or authorization to exceed four. Keep same-target requests sequential inside one worker. The 20/4 cohort must measure the first four jobs' start delay separately from matrix throttling; revert to two if runner wait, API pressure, failures, or backlog growth are unacceptable. Never infer capacity from the GitHub-hosted plan's theoretical maximum.

## Provider content-generation boundary

GitHub's published secondary-rate-limit guidance generally caps content-generating requests at 80/minute and 500/hour, including actions through the web UI, REST API, and GraphQL API. One Issue per logical request therefore cannot sustain 100 distinct Issues/minute (6,000 Issue creations/hour), even before Gateway marker writes, workflow dispatches, or target-side content creation. Increasing `queue_max_batch` or `dispatch_max_workers` does not remove this provider boundary.

The 10/2 and 20/4 profiles above are bounded tuning steps for the existing single-request queue; they are not evidence that the one-Issue-per-request architecture can reach 100 logical requests/minute. ADR-0010 proposes a separate, repository-local `gateway-batch:v1` envelope: one durable Issue and one bounded batch workflow represent many read-only subrequests, with per-subrequest identity and results, a single queue-state writer, and sequential execution within each same-target worker group.

Until the batch workflow and its recovery path are implemented and measured:
- keep the current single-request path and production defaults unchanged;
- do not claim 100 logical requests/minute;
- do not claim 100 content-generating target mutations/minute;
- restrict the proposed 100/minute target to read-only logical subrequests and measure write-heavy workloads separately.

Reference: [ADR-0010 — Durable batch envelopes](../architecture/decisions/ADR-0010-durable-batch-envelopes.md) and [GitHub secondary rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api).


## 2026-12-27 post-merge operating note

The post-merge evidence for PR #17685 is recorded in [the API usage baseline report](api-usage-baseline-report.md#post-merge-active-queue-observations--pr-17685-2026-12-27). Active-queue scan API calls and scan elapsed time fell materially, while the two scheduled samples kept oldest queued age at 0–30 seconds. Queue-continuation samples still experienced 150–200 seconds of hosted-runner wait; treat that as a separate runner-capacity signal, not queue-scan execution time. Production defaults remain batch=5 / workers=1, and no 100/minute capacity claim is made.
