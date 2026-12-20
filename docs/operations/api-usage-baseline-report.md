# Sanitized API usage baseline report

The repository has two offline reporters for different artifact generations:

- `scripts/report_api_usage_baseline.py` is retained for historical schema-v1 artifacts and the latency baseline recorded below.
- `scripts/aggregate_gateway_api_usage.py` is the current schema-v4 path. It aggregates installation-only operation-variant/resource-class cost and timestamped quota snapshots, and optionally evaluates shadow candidates. Neither reporter calls GitHub or changes queue state.

## Collecting current schema-v4 samples

Download the JSON file from each relevant Actions artifact into a directory, then run the bounded aggregator with explicit freshness windows:

    python scripts/aggregate_gateway_api_usage.py --input-dir artifacts/current --snapshot-max-age-seconds "$SNAPSHOT_MAX_AGE_SECONDS" --cost-sample-max-age-seconds "$COST_SAMPLE_MAX_AGE_SECONDS" --output admission-observations.json --summary admission-observations.md

Both freshness values must be selected by the operator; the command does not invent defaults. The aggregator keeps only installation-credential evidence for capacity calculations, filters stale/future cost samples and quota snapshots, and publishes nearest-rank p50/p95 operation-variant/resource costs only after five valid samples for every observed resource bucket. Variants isolate GraphQL queries from mutations and distinguish Bootstrap submodes. Secondary-limit retry-after is reported as a global cooldown, separate from Core headroom.

Optional shadow evaluation requires both `--policy-json` and `--candidates-json`. The policy file must contain every resource reserve and all measured limits. The candidate file must use hashed target identifiers and trusted mutation classification. The evaluator writes decisions only; it does not dispatch, defer, or mutate requests. The queue workflow now uploads a privacy-safe snapshot of active requests and validated due candidates in the current batch window (including target-serialization deferrals) with SHA-256 request/target identifiers. The manual-only `gateway-admission-observer.yml` workflow downloads usage and latest candidate artifacts and aggregates them using operator-supplied freshness windows. It emits shadow decisions only when the reviewed `GATEWAY_ADMISSION_POLICY_JSON` repository variable is configured; otherwise it publishes telemetry only.

## Interpretation rules

- installation identifies App installation-token requests; job_token identifies the workflow-scoped GITHUB_TOKEN control plane.
- Route families are normalized. The report rejects unexpected group or rate-limit fields so raw URLs, repository names, refs, and credential material cannot be silently included.
- Per-request group latency is an average within each artifact. Its p50/p95 are percentiles across artifacts, not individual-request latency percentiles.
- minimum_remaining_observed is a cumulative provider snapshot, not an operation cost or quota delta. Never subtract it across unrelated artifacts unless the reset window and installation identity are proven identical.
- The report does not select concurrency limits, retry budgets, or reserve percentages. Those decisions remain deferred until the workload matrix has enough comparable samples.

## Current evidence

Five comparable live queue-scan artifacts are recorded in Issue #9898:

| Workflow run | Artifact ID | Requests | Operation elapsed |
|---|---:|---:|---:|
| #50514496315 | 17319804959 | 19 | 8,808 ms |
| #50514569318 | 17320068879 | 18 | 7,246 ms |
| #50514591264 | 17320093013 | 18 | 7,064 ms |
| #50514755735 | 17320601818 | 19 | 6,531 ms |
| #50514813203 | 17320970554 | 18 | 5,642 ms |

For this narrow window, queue-scan operation elapsed p50 is 7,064 ms and nearest-rank p95 is 8,808 ms (92 total API attempts). App installation Actions inventory made 9 GETs per run; group elapsed p50/p95 is 3,180/4,233 ms and per-run average request latency p50/p95 is 353.33/470.33 ms. Job-token Search made 7 GETs per run; group elapsed p50/p95 is 2,903/3,146 ms and per-run average request latency p50/p95 is 414.71/449.43 ms.

The minimum remaining snapshots were 1,697 (installation Core), 4,875 (job-token Core), and 16 (job-token Search). They are cumulative snapshots, not per-run quota deltas. This satisfies the five-sample threshold only for queue scanning in one short, non-peak window. It does not establish a production-wide baseline or justify capacity defaults. Preview wake recovery, scheduled recovery, Apply execution, and remaining direct App-token workflow clients still need comparable samples; preview-wake artifact capture was added by merged PR #9920 and awaits the next legitimate preview wake.
