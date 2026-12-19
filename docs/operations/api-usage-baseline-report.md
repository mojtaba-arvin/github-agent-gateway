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

The first live queue artifact is recorded in Issue #9898 (run #50514496315). It is one sample and does not satisfy the five-sample threshold.
