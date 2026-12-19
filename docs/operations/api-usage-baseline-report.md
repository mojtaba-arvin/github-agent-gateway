# Sanitized API usage baseline report

scripts/report_api_usage_baseline.py aggregates sanitized gateway-api-usage artifacts. It does not call GitHub or make additional API requests.

## Collecting samples

Download the JSON file from each relevant Actions artifact and pass the extracted files to the reporter:

    python scripts/report_api_usage_baseline.py artifacts/queue/*.json --min-samples 5 --output api-capacity-baseline.json

The report keeps operation/capability classes separate and calculates nearest-rank p50/p95 for operation elapsed time and per-run average request elapsed time for each normalized credential/route/method/status group. It marks an operation class as insufficient until it has at least five samples.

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
