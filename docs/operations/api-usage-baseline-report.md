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

The minimum remaining snapshots were 1,697 (installation Core), 4,875 (job-token Core), and 16 (job-token Search). They are cumulative snapshots, not per-run quota deltas. This satisfies the five-sample threshold only for queue scanning in one short, non-peak window. It does not establish a production-wide baseline or justify capacity defaults. Preview wake recovery now has five successful direct-wake samples and two additional cancellation/continuation recovery observations (see the 2026-12-26 refresh below). Scheduled recovery, Apply execution, mixed workloads, and remaining direct App-token workflow clients still need their own comparable populations.


## Current admission observer evidence (2026-12-20)

The manual-only schema-v4 observer completed after its GH-001 correlation and workspace-import fixes. Run [#50622259208](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/50622259208) published artifact [#17364252427](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/50622259208/artifacts/17364252427) (SHA-256 `c39106c407d1f57cb577599424779e3d462e2dc3386df69b34ddfa3e799e4f8b`). Its manifest records six valid usage artifacts and a downloaded candidate snapshot [#17364422993](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/50622259208/artifacts/17364422993).

| Operation | Resource | Samples | p50 cost units | p95 cost units | Status |
|---|---|---:|---:|---:|---|
| `workflow.dispatch/default` | REST Core | 5 | 8 | 11 | Ready |
| `rest.refs.delete/default` | REST Core | 1 | — | — | Insufficient samples |

The latest fresh installation Core snapshot reported 5,618 remaining units. Two older rate-limit snapshots were stale and excluded. Remaining units are cumulative provider snapshots, not per-operation cost deltas.

The candidate snapshot contained one active `workflow.dispatch` and zero due candidates. Therefore this run validates collection and aggregation, but it does not yet demonstrate a shadow admission or deferral decision. `GATEWAY_ADMISSION_POLICY_JSON` remains unconfigured (`policy_configured=false`, `shadow_decisions_enabled=false`). No numeric production concurrency, reserve, or retry defaults are selected from this narrow workload sample.

The observer remains manual-only and read-only. Broader workload coverage, a reviewed shadow-only policy configuration, and a bounded candidate set that exercises safe deferral are still required before the live acceptance criterion or production-default boundary can be marked complete.


## Paginated 14-day admission observation (2026-12-20)

The bounded artifact inventory pagination fix was merged in PR #10234. The subsequent manual-only observer run [#50624605567](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/50624605567) used a 900-second rate-limit snapshot freshness window and a 1,209,600-second (14-day) operation-cost window.

- 99 usage artifacts were downloaded and all 99 were valid schema-v4 installation telemetry artifacts.
- No cost artifacts were stale or future-dated.
- The metadata scan visited 6 pages and hit the 100-artifact selection bound (inventory_truncated=true). The report is therefore a bounded recent sample, not a complete inventory of all 4,873 repository artifacts.
- The latest candidate snapshot was read back from artifact [#17365571121](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/50624573556/artifacts/17365571121). It contained one active workflow.dispatch and one due, read-only rest.rulesets.get request. The active request had a known cost distribution; the queued rest.rulesets.get operation did not.

| Operation | Resource | Samples | p50 cost units | p95 cost units | Status |
|---|---|---:|---:|---:|---|
| rest.refs.delete/default | REST Core | 76 | 26 | 39 | Ready |
| workflow.dispatch/default | REST Core | 11 | 8 | 11 | Ready |
| gateway.instance.qualify/default | REST Core | 10 | 9 | 9 | Ready |
| rest.branch_protection.get/default | REST Core | 1 | — | — | Insufficient samples |
| rest.rulesets.list/default | REST Core | 1 | — | — | Insufficient samples |

The latest fresh installation REST Core budget reported 5,201 remaining units, observed at epoch 1,797,769,385 with reset at epoch 1,797,770,457. There were 89 stale rate-limit snapshots; only one fresh resource-budget snapshot remained eligible. No fresh GraphQL Points, Search, Upload, or secondary-limit budget was available in this observation.

The policy remains unconfigured (policy_configured=false, shadow_decisions_enabled=false). No numeric global in-flight limit or recovery reservation is inferred from this report. The artifact scan reached its configured selection bound, the latest queued rest.rulesets.get candidate lacks five cost samples, and the fresh capacity evidence covers only REST Core. This run validates the expanded cost-sample coverage but does not yet satisfy controlled shadow/live acceptance.


## Controlled workload matrix — execution contract for #9898

The existing five-run queue-scan sample is one workload class only. It must not be reused as evidence for preview wake, scheduled recovery, Apply, Bootstrap, or instance qualification. Collect each class independently and retain the exact workflow run and artifact identifiers.

| Workload class | Representative operation | Credential population to report separately | Minimum comparable observations | Required outcome fields |
|---|---|---|---:|---|
| Read-heavy | ruleset / repository qualification reads | App installation; workflow GITHUB_TOKEN | 5 | API attempts, normalized route family, resource bucket, elapsed time, status class |
| Write-heavy | bounded PR/ref mutation fixture | App installation | 5 | Above plus mutation accepted/read-back/ambiguous classification |
| Bootstrap | Preview and Apply, separated by mode | App installation and target workflow token | 5 per mode | Above plus selected/deferred count and terminal result |
| Instance qualification | qualification read sequence | App installation | 5 | Above plus operation-level resource cost map |
| Mixed independent targets | bounded requests across distinct targets | App installation | 5 | Above plus active count, target-hash count, admission/defer reason |
| Preview wake | preview-triggered queue continuation | App installation vs workflow token | 5 | Preview-to-wake delay, runner wait, API elapsed, queue age |
| Scheduled recovery | scheduled queue scan / recovery | App installation vs workflow token | 5 | Due, selected, deferred, oldest age, continuation delay |
| Apply execution | target Apply workflow | App installation vs target workflow token | 5 | Dispatch-to-start, runner wait, execution duration, reconciliation outcome |

### Capture and comparison rules

1. A sample is one completed logical workflow run for the named class and mode. Retries within a run remain attempts of that sample; they are not independent samples.
2. Keep App installation-token API calls separate from Gateway GITHUB_TOKEN control-plane calls and target workflow execution. Never combine their rate-limit budgets.
3. For each API sample retain only sanitized fields: operation and variant, credential class, API family, normalized route family, resource bucket, attempt count, elapsed milliseconds, status class, and timestamped allowlisted rate-limit snapshot. Do not retain raw URLs, repository names, refs, request/response bodies, authorization material, or unapproved headers.
4. Calculate runner wait only from the exact job's started_at - created_at when a runner is assigned and timestamps are valid. Record queued jobs without a runner as censored age at observation time; do not include them in completed-wait percentiles. Keep job execution duration separate.
5. Publish nearest-rank p50/p95 only at n>=5 within the same class, mode, credential population, and resource bucket. Do not pool unlike workloads to reach five samples.
6. A rate-limit remaining value is a cumulative provider snapshot. Do not subtract snapshots or attribute a quota delta to an operation unless installation identity and reset window are demonstrably identical.
7. Exercise 403 permission denial, explicit rate-limit deferral, cancellation, runner queueing, and ambiguous post-mutation read-back with fixtures or naturally occurring bounded events. Never deliberately exhaust production quota or blindly replay an ambiguous mutation.
8. Record missing populations as gaps, not zero-cost observations. Do not configure GATEWAY_ADMISSION_POLICY_JSON, production concurrency, reserve, or retry defaults from incomplete evidence.

### Evidence ledger template

For every sample, append a row to the report or link a machine-readable sanitized artifact:

| Class / mode | Run ID | Artifact ID | Credential class | Resource bucket | Sample timestamp (UTC) | API attempts | Runner wait (s) | Execution (s) | Status / censoring |
|---|---:|---:|---|---|---|---:|---:|---:|---|
| Queue scan | #51354014592 | 17671122217 | installation | REST Core | 2026-12-23 14:18:29 | 13 total / 3 installation | 8 | 17 | success |
| Queue scan | #51352889127 | 17670978905 | installation | REST Core | 2026-12-23 14:13:03 | 14 total / 3 installation | 6 | 19 | success |
| Queue scan | #51353928843 | 17671353159 | installation | REST Core | 2026-12-23 14:18:00 | 14 total / 3 installation | 6 | 22 | success |
| Queue scan | #51351678785 | 17670612878 | installation | REST Core | 2026-12-23 14:08:07 | 49 total / 11 installation | 24 | 58 | success |
| Queue scan | #51352447665 | 17670927610 | installation | REST Core | 2026-12-23 14:11:02 | 15 total / 3 installation | 7 | 23 | success |
| Queue scan | #51352964599 | 17671680951 | installation | REST Core | 2026-12-23 14:13:26 | 13 total / 3 installation | 6 | 14 | success |
| Queue scan | #51346002987 | 17670555428 | installation | REST Core | 2026-12-23 13:59:26 | 40 total / 3 installation | 1,192 | 60 | success |

The seven rows above are newly read-back, completed logical queue-scan runs. Their 158 total API attempts include both installation and job-token traffic; only the 29 installation REST Core calls belong to the App installation budget. Do not combine the job-token Search/Core groups with installation usage. For these seven samples, queue-scan operation elapsed p50/p95 is 6,653/25,942 ms; installation REST Core group elapsed p50/p95 is 1,776/4,004 ms. The corresponding `discover` job runner wait p50/p95 is 7/1,192 seconds and execution p50/p95 is 22/60 seconds. The 1,192-second wait is a real outlier (job created 13:38:49Z, started 13:58:41Z), not API latency. These seven samples qualify only the queue-scan class in this observed window; they do not complete the other workload classes or authorize production limits.

| Queue scan | #51365600549 | 17675897656 | installation | REST Core | 2026-12-23 15:13:06 | 14 total / 3 installation | not captured | not captured | success |

A further successful queue-scan sample was read back from run #51365600549. Its schema-v4 artifact records 14 total API attempts, including 3 App installation REST Core requests, with a 7,096 ms operation elapsed time and a 2,595 ms installation REST Core group elapsed time. The exact job-level created/started/completed timestamps were not available from the retrieved job record, so runner wait and execution are intentionally left unreported. This is an eighth queue-scan observation only; it does not add coverage to any other workload class.

| Queue scan | #51365950448 | 17677680245 | installation | REST Core | 2026-12-23 15:14:41 | 14 total / 3 installation | not captured | not captured | success |

Run #51365950448 produced a schema-v4 queue usage artifact with 14 total API attempts, including 3 App installation REST Core requests. Queue operation elapsed was 6,122 ms and the installation REST Core group elapsed was 1,946 ms. Job-level timestamps were not exposed in the retrieved record, so runner wait and execution are not reported. The matching candidate artifact #17676616831 contained one due, read-only `rest.rulesets.get` request, zero active requests, and no truncation. This is not a mixed-target mutation or an admission-deferral sample; it only confirms the candidate snapshot's read-only due-request state.


| Queue scan | #51366202178 | 17677615216 | installation | REST Core | 2026-12-23 15:15:48 | 14 total / 3 installation | not captured | not captured | success |

Run #51366202178 is a completed Gateway Apply-queue discover run whose schema-v4 telemetry identifies the logical operation as `gateway.queue.scan/default`. It records 14 total API attempts, including 3 App installation REST Core requests; operation elapsed was 5,476 ms and installation REST Core group elapsed was 1,441 ms. The remaining 11 attempts belong to the job token (Search and Core) and are not installation-budget consumption. Exact job-level timestamps were not exposed in the retrieved job record, so runner wait and execution remain unreported. This is an additional queue-scan sample only; it is not counted as an Apply target-execution sample.


## Target lifecycle observer discovery — idle scans (2026-12-23)

Five completed `Gateway target workflow lifecycle observer` runs were read back with their exact schema-v4 discovery artifacts. In all five runs, `discover` succeeded and the `observe` matrix job was skipped because discovery returned no pending lifecycle records. These are comparable **idle discovery** samples, not target workflow execution, target observation, preview wake, or Apply samples.

| Run ID | Artifact ID | Discovery elapsed (ms) | Installation GraphQL calls / elapsed (ms) | Installation REST Core calls / elapsed (ms) | Result |
|---:|---:|---:|---:|---:|---|
| 51365701367 | 17675579958 | 15,039 | 40 / 12,498 | 4 / 2,541 | discover success; observe skipped |
| 51365849761 | 17675039149 | 15,684 | 40 / 12,842 | 4 / 2,842 | discover success; observe skipped |
| 51366390824 | 17675479190 | 17,929 | 40 / 14,798 | 4 / 3,131 | discover success; observe skipped |
| 51352284832 | 17671770441 | 18,873 | 40 / 15,295 | 4 / 3,578 | discover success; observe skipped |
| 51366292108 | 17676089127 | 22,677 | 40 / 18,562 | 4 / 4,115 | discover success; observe skipped |

Nearest-rank statistics for this single idle-discovery class (n=5): discovery elapsed p50/p95 **17,929 / 22,677 ms**; installation GraphQL group elapsed p50/p95 **14,798 / 18,562 ms**; installation REST Core group elapsed p50/p95 **3,131 / 4,115 ms**. Each run recorded 40 installation GraphQL points and 4 installation REST Core calls, all with 2xx status. Resource snapshots are retained in the individual artifacts and must not be subtracted across runs because they are cumulative snapshots.

Interpretation: the observer's idle discovery pass has a measurable GraphQL-heavy API footprint even when it finds no lifecycle work. This qualifies only the `gateway.target_workflow_observer/discover` idle class. Since the `observe` job was skipped in all five runs, this sample does not provide target Actions-read cost, mutation/read-back evidence, runner wait, target execution time, or any Apply/Preview workload coverage. Do not treat the five discovery runs as the missing five Apply or target-observation samples.


### Root-cause attribution and post-prefilter live validation (2026-12-23)

Five pre-change idle observer runs (IDs 51365701367, 51365849761, 51366390824, 51352284832, 51366292108) each fetched 40 GraphQL batches and 4 REST Core requests. Live inventory established the source: `gateway-target-run` matched zero issues; `gateway-manual-review` matched 200 issues across two REST pages, all closed. Inspection of all 200 bodies found no `workflow.run.cancel` request envelope (7 other Gateway envelopes and 193 legacy/non-envelope bodies). The observer nevertheless loaded comments for all 200 manual-review issues, causing 40 GraphQL calls at five issues per batch.

The safe prefilter was implemented and merged in PR #13740 (commit `82da6e5d1deae630ac42313b5f43892446aac9a1`) and tracked by #13735. It selects only exact `gateway-request:v1` envelopes with operation `workflow.run.cancel` before comment retrieval; the existing authenticated result/run validator remains authoritative and closed cancellation issues remain eligible.

The first post-change run with an actual lifecycle candidate was [#51367894977](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/51367894977). Its discover artifact #17677063097 recorded 5 API attempts (1 GraphQL call / 1 point, 4 REST Core calls) and 5,558 ms elapsed. Verify/observe artifact #17678251077 recorded 2 verification calls (807 ms) and 13 observation calls (6,508 ms); the observe job completed successfully and target Issue #13739 was closed. This run did not perform the former 40 GraphQL batches over the 200 unrelated manual-review issues.

Compared with the five pre-change idle samples, the post-change candidate discovery used 1 rather than 40 GraphQL calls and 5 rather than 44 total discovery API attempts. This is a bounded live validation with one real candidate, not an idle-to-idle controlled benchmark or a general production percentile. It does not provide Preview wake or Apply execution capacity evidence.


### Additional post-prefilter idle observer samples (2026-12-23)

Two additional post-prefilter **idle** observer runs provide direct no-candidate validation. In both runs, discovery succeeded and the `observe` job was skipped:

| Run ID | Artifact ID | Discovery elapsed | API attempts | GraphQL calls | REST Core calls |
|---:|---:|---:|---:|---:|---:|
| 51368228505 | 17677122794 | 2,785 ms | 4 | 0 | 4 |
| 51368388918 | 17677382438 | 2,821 ms | 4 | 0 | 4 |

Both artifacts report installation credentials and successful 2xx REST calls. No GraphQL groups are present. These two idle samples are consistent with the prefilter eliminating the previous 40 GraphQL comment batches. The sample size is only n=2, so no p50/p95 is published and this does not meet the five-observation controlled-baseline requirement. Together with the candidate-bearing run #51367894977 (1 GraphQL + 4 REST calls), these runs show the optimized discovery path retains the ability to discover a real candidate while avoiding comment reads for irrelevant manual-review issues.


### Candidate-snapshot artifacts excluded from API-cost baselines (2026-12-23)

The following schema-v1 `gateway-admission-candidates` artifacts were downloaded and read back while auditing the #9898 evidence inventory:

| Queue workflow run | Candidate artifact | Snapshot contents | Baseline treatment |
|---:|---:|---|---|
| #51352447665 | #17671601186 | Three active requests and three queued/due requests, with hashed target IDs and operation labels | Exclude from API-cost samples: no per-request API attempt timing, credential/resource cost groups, or rate-limit snapshots |
| #51352129043 | #17671815139 | Three active requests and eight queued/due requests, with hashed target IDs and operation labels | Exclude from API-cost samples for the same reason |
| #51365600549 | #17675923890 | No active requests and one due read-only `rest.rulesets.list` candidate | Exclude from API-cost samples; this is candidate-state evidence, not request telemetry |

These artifacts are useful for understanding the queue's active/due candidate population and target-isolation state at the observation time. They are **not** schema-v4 API-usage artifacts and must not be counted toward the five-sample requirement for API cost, quota headroom, runner wait, or completed operation latency. The matching queue-scan usage artifact for run #51365600549 remains a separate sample (14 total attempts, including 3 App-installation REST Core attempts); the candidate snapshot does not add another independent cost observation.

No request payloads or repository names are present in these candidate snapshots; request and target identifiers are SHA-256 values. Keep candidate-state evidence separate from operation telemetry in all future aggregation and capacity decisions.


## Live capability-operation samples and runner timing (2026-12-23)

A fresh audit of the latest 20 `gateway-api-usage-*` schema-v4 artifacts identified three comparable operation populations. All listed artifacts were downloaded and parsed; exact `execute` job timestamps were read from the corresponding workflow runs. Runner wait is `started_at - created_at`; execution is `completed_at - started_at`. These are capability-operation workflow samples, not queue-scan samples, and must remain a separate workload population.

### `workflow.dispatch/default` — GH-001

Five completed, successful runs each recorded eight App-installation REST Core attempts and eight known cost units. Nearest-rank p50/p95 operation elapsed was **4,263 / 4,633 ms**; per-artifact REST Core elapsed was the same. Runner wait p50/p95 was **7 / 19 s** and execute-job duration p50/p95 was **34 / 37 s**.

| Run ID | Artifact ID | Operation elapsed (ms) | REST Core attempts / cost units | Runner wait (s) | Execute duration (s) | Outcome |
|---:|---:|---:|---:|---:|---:|---|
| 51367747899 | 17676717990 | 4,263 | 8 / 8 | 7 | 29 | success |
| 51368539258 | 17677287458 | 4,633 | 8 / 8 | 7 | 37 | success |
| 51369109458 | 17677319864 | 4,459 | 8 / 8 | 6 | 34 | success |
| 51370466145 | 17679530591 | 3,630 | 8 / 8 | 7 | 29 | success |
| 51371400495 | 17679141139 | 3,714 | 8 / 8 | 19 | 37 | success |

This qualifies five observations for the `workflow.dispatch/default` App-installation REST Core operation-cost bucket. It does not qualify Bootstrap Preview/Apply end-to-end, queue wake, or target execution.

### `rest.refs.delete/default` — GH-005

At the 2026-12-27 cutoff, fourteen completed attempts were read back, with six successful mutations and eight fail-closed rejections (seven `STALE_DEFAULT_BRANCH_SHA`, one `GITHUB_NOT_FOUND`). All 14 had App-installation REST Core telemetry; the six successful runs also had Search telemetry (n=6). The 2026-12-28 addendum below adds a seventh successful mutation (15 attempts total). The capacity statistics in this historical section remain the original **six-success sample**; early precondition rejects do not dilute mutation-path cost:

- Operation elapsed p50/p95: **10,682 / 11,078 ms**.
- REST Core attempts and known cost units p50/p95: **29 / 31**.
- REST Core group elapsed p50/p95: **9,906 / 10,428 ms**.
- Search attempts and known cost units p50/p95: **2 / 2**; Search group elapsed p50/p95: **739 / 850 ms**.
- Successful-run Runner wait p50/p95: **7 / 9 s**; execute-job duration p50/p95: **30 / 41 s**.

The rejected attempts remain in the ledger because they consumed real API and runner capacity. They are not successful write executions. One stale-SHA rejection waited 1,219 seconds for a runner; this is a real outlier and is not mixed into the successful-mutation runner percentile above.

| Run ID | Artifact ID | Operation elapsed (ms) | REST Core attempts | Search attempts | Runner wait (s) | Execute duration (s) | Outcome |
|---:|---:|---:|---:|---:|---:|---:|---|
| 51351335078 | 17671565753 | 1,040 | 3 | 0 | 22 | 22 | rejected: GitHub 404 / not found |
| 51345969167 | 17670685456 | 1,759 | 4 | 0 | 1,219 | 27 | rejected: stale default-branch SHA |
| 51352106635 | 17671185730 | 2,747 | 4 | 0 | 7 | 28 | rejected: stale default-branch SHA |
| 51352540779 | 17670399205 | 1,566 | 4 | 0 | 16 | 31 | rejected: stale default-branch SHA |
| 51352640886 | 17670833250 | 1,190 | 4 | 0 | 7 | 22 | rejected: stale default-branch SHA |
| 51366882498 | 17676862056 | 2,168 | 4 | 0 | 7 | 26 | rejected: stale default-branch SHA |
| 51367328669 | 17677386594 | 1,425 | 4 | 0 | 7 | 25 | rejected: stale default-branch SHA |
| 51369938393 | 17678651877 | 2,243 | 4 | 0 | 8 | 28 | rejected: stale default-branch SHA |
| 51352270125 | 17670842950 | 9,041 | 29 | 2 | 7 | 30 | success |
| 51352116242 | 17671216650 | 11,078 | 29 | 2 | 7 | 32 | success |
| 51370352473 | 17677313594 | 10,898 | 27 | 2 | 6 | 34 | success |
| 51370990472 | 17678616684 | 11,033 | 31 | 2 | 9 | 29 | success |
| 51371107039 | 17678623246 | 9,273 | 29 | 2 | 8 | 30 | success |
| 51371287233 | 17679585769 | 10,682 | 29 | 2 | 7 | 41 | success |

The eight rejected runs did not perform the requested ref mutation. Seven were rejected at `branch_ref_precondition` with `STALE_DEFAULT_BRANCH_SHA`; one failed at `branch_ref_lookup` with `GITHUB_NOT_FOUND`. The original 14-run population is strongly bimodal because fail-closed precondition checks are much cheaper than the full mutation path. Do not combine the two modes to derive a single mutation cost. The original six successful samples met the five-observation threshold for this narrow GH-005 operation bucket; the seventh success is recorded separately below. These samples do not establish a representative cross-capability write-heavy baseline or sustained 100/min throughput.
### `rest.pull_requests.update_branch/default` — GH-020

Six completed attempts are available, five successful and one fail-closed rejection. All six have App-installation REST Core telemetry. The five successful executions satisfy the five-run minimum for this operation bucket. Across all six attempts, nearest-rank p50/p95 operation elapsed was **4,705 / 6,421 ms**; runner wait p50/p95 was **7 / 22 s** and execute-job duration p50/p95 was **30 / 36 s**. The failed attempt was rejected because the PR was already closed/merged; it did not perform a branch update.

| Run ID | Artifact ID | Operation elapsed (ms) | REST Core attempts | Runner wait (s) | Execute duration (s) | Outcome |
|---:|---:|---:|---:|---:|---:|---|
| 51351172974 | 17671225272 | 948 | 2 | 22 | 30 | rejected: PR not open/unmerged |
| 51354000736 | 17672210980 | 5,714 | 10 | 7 | 31 | success |
| 51366274485 | 17676707923 | 6,421 | 11 | 6 | 35 | success |
| 51367625588 | 17677366935 | 4,721 | 11 | 18 | 36 | success |
| 51368210051 | 17676957638 | 4,705 | 11 | 7 | 28 | success |
| 51369486709 | 17679130308 | 4,489 | 11 | 7 | 26 | success |

The rejected attempt failed at execution with `EXECUTION_FAILED`: the target PR was not open and unmerged. It remains a valid API-attempt cost observation but not a successful branch-update execution.
These operation-level observations improve GH-001/GH-005 cost and runner evidence. They do not replace the required five-sample populations for Preview, Bootstrap Apply, scheduled recovery, mixed independent targets, or target CI. In particular, they do not justify enabling production admission or selecting concurrency/reserve defaults.


### Preview duplicate-validation telemetry — request-only variant (2026-12-23)

After PR #13756 merged (commit `3ec953e1785a88e1aa3f3624ba69f3b60803db5e`), six naturally occurring successful Preview runs produced the new schema-v4 duplicate-validation artifact. All six are the same `gateway.inbox.preview.duplicate_validation/duplicate_validation_request_only` operation variant, one `job_token` GraphQL request each, resource class `graphql_points`, observed cost **1 point** each. The request elapsed values are the measured GraphQL HTTP durations, not total Preview job duration. For this six-sample request-only population, GraphQL request elapsed p50/p95 is **930 / 2,083 ms**, runner wait p50/p95 is **7 / 8 s**, and Preview job duration p50/p95 is **12 / 16 s**.

| Preview run | Artifact ID | GraphQL request elapsed (ms) | Cost units | Runner wait (s) | Preview job duration (s) | Outcome |
|---:|---:|---:|---:|---:|---:|---|
| 51372296747 | 17679810989 | 930 | 1 | 8 | 10 | success |
| 51372313400 | 17679950808 | 999 | 1 | 7 | 12 | success |
| 51372673724 | 17680130475 | 531 | 1 | 7 | 11 | success |
| 51372731449 | 17680265204 | 674 | 1 | 6 | 13 | success |
| 51373109821 | 17680441056 | 2,083 | 1 | 6 | 12 | success |
| 51373663167 | 17677729752 | 2,055 | 1 | 8 | 16 | success |

This meets the five-observation threshold **only** for the request-only Preview duplicate-validation variant and its job-token GraphQL Points bucket. All six artifacts contain a single job-token GraphQL attempt, and their rate-limit remaining values are cumulative provider snapshots with reset timestamps; do not subtract them across runs. These samples do not cover the idempotency-enabled Preview variant, App-installation traffic, Preview-to-queue wake, or Apply target execution. Do not combine them with installation-token operation costs or claim a complete Preview/Bootstrap capacity baseline yet.
### Second post-prefilter candidate-bearing observer run (2026-12-23)

Run [#51373439789](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/51373439789) discovered one real lifecycle candidate and completed both discovery and observation successfully. Its discover artifact #17677569924 recorded 5 installation attempts (1 GraphQL Points request and 4 REST Core requests) over 3,136 ms. The verification artifact recorded 2 REST Core GETs over 862 ms. The observe artifact recorded 18 REST Core attempts over 9,070 ms, including one DELETE, four PATCH/POST mutation calls combined, and the remaining read operations; all listed groups were successful except one 4xx label lookup. The discover job runner wait/execution were 8 / 10 seconds; the observe job runner wait/execution were 7 / 22 seconds. The observe job completed successfully.

This is a second candidate-bearing post-prefilter live validation, not a five-sample observer-with-candidate baseline. Together with run #51367894977 it demonstrates that the prefilter still finds and processes real lifecycle work, but it does not qualify target Apply execution or sustained capacity. The 4xx label lookup is retained as a status-class observation and is not interpreted as a successful mutation.


### Instance qualification read sequence — five live samples (2026-12-23)

Five completed, successful schema-v4 artifacts qualify the narrow GH-022 `gateway.instance.qualify/default` App-installation REST Core operation bucket. Each run recorded nine REST Core attempts and nine known cost units. Operation elapsed p50/p95 was **3,194 / 4,163 ms**. Runner wait p50/p95 was **23 / 285 s**; execute-job duration p50/p95 was **28 / 35 s**. The 285-second runner wait is a real outlier and remains visible.

| Run ID | Artifact ID | Operation elapsed (ms) | REST Core attempts / cost units | Runner wait (s) | Execute duration (s) | Outcome |
|---:|---:|---:|---:|---:|---:|---|
| 51351947982 | 17670467202 | 3,194 | 9 / 9 | 19 | 35 | success |
| 51350127839 | 17671006954 | 4,163 | 9 / 9 | 285 | 30 | success |
| 51351330462 | 17671022197 | 3,361 | 9 / 9 | 23 | 28 | success |
| 51351339723 | 17671390021 | 2,361 | 9 / 9 | 33 | 22 | success |
| 51368949830 | 17677891649 | 2,859 | 9 / 9 | 8 | 24 | success |

This meets the five-observation threshold for this narrow instance-qualification operation and REST Core resource bucket. It does not establish a general read-heavy baseline for every repository/ruleset read operation, nor does it cover Bootstrap Preview/Apply, scheduled recovery, or target execution. The cumulative remaining-unit snapshots in these artifacts are not per-operation quota deltas.


### Scheduled stale-run recovery — five successful live samples (2026-12-21 to 2026-12-22)

The following five runs were triggered by the repository's scheduled recovery path (`event=schedule`), not manual dispatch. The `recover` job completed successfully in all five. Each exact stale-run-recovery artifact records `gateway.queue.wake_recovery/default`, 15 job-token API attempts: 7 Search requests and 8 REST Core requests. The one branch lookup returning 4xx is retained as a failed lookup, not counted as a successful read. No secondary-limit event was recorded in these artifacts.

| Scheduled run | Artifact ID | Operation elapsed (ms) | Search calls | REST Core calls | Runner wait (s) | Recover job (s) | Outcome |
|---:|---:|---:|---:|---:|---:|---:|---|
| 50855920352 | 17460463772 | 7,496 | 7 | 8 | 8 | 17 | success |
| 50927602554 | 17493115087 | 4,651 | 7 | 8 | 7 | 12 | success |
| 50971304909 | 17510822462 | 5,419 | 7 | 8 | 39 | 12 | success |
| 51051353392 | 17541969833 | 6,692 | 7 | 8 | 6 | 14 | success |
| 51145124005 | 17583107591 | 6,119 | 7 | 8 | 33 | 15 | success |

For this exact scheduled recovery operation and job-token credential population, operation elapsed p50/p95 is **6,119 / 7,496 ms**, runner wait p50/p95 is **8 / 39 s**, and recover-job duration p50/p95 is **14 / 17 s**. These samples are not App-installation budget evidence. They qualify the scheduled stale-run recovery read sequence only; they do not qualify the separate queue reconciliation job, Preview-to-queue wake, or Apply target execution.

### Idempotency-enabled Preview duplicate-validation — five live samples (2026-12-23)

Five naturally occurring successful Gateway Issue Inbox Preview runs were created by five distinct authenticated Gateway `workflow.dispatch` requests, each with a unique request ID and unique idempotency key. All five artifacts explicitly identify `gateway.inbox.preview.duplicate_validation/duplicate_validation_with_idempotency`, one successful job-token GraphQL request, resource class `graphql_points`, and one observed Point. The operation variant proves the idempotency search branch was included; these are not request-only samples.

| Source Issue | Preview run | Artifact ID | GraphQL elapsed (ms) | Cost (points) | Runner wait (s) | Preview job (s) | Outcome |
|---:|---:|---:|---:|---:|---:|---:|---|
| 13791 | 51375703550 | 17680247763 | 690 | 1 | 17 | 14 | success |
| 13792 | 51375707025 | 17680109590 | 138 | 1 | 17 | 12 | success |
| 13793 | 51375712323 | 17679992764 | 2,417 | 1 | 30 | 21 | success |
| 13794 | 51375718447 | 17681231187 | 3,864 | 1 | 30 | 22 | success |
| 13795 | 51375724295 | 17681305743 | 701 | 1 | 31 | 13 | success |

For this exact request-only-independent, idempotency-enabled Preview variant, GraphQL elapsed p50/p95 is **701 / 3,864 ms**, runner wait p50/p95 is **30 / 31 s**, and Preview job duration p50/p95 is **14 / 22 s**. Each artifact is a separate successful run and has its own generated timestamp. Provider remaining-unit snapshots are cumulative and must not be subtracted across runs.

These five samples satisfy the minimum count for the **job-token GraphQL Points** cost bucket of this exact Preview variant only. The artifacts contain only sanitized route-family aggregates and provider resource snapshots; no GraphQL document, variables, request body, issue number, or repository identifier is persisted in the telemetry JSON. They do not measure App-installation GraphQL Points, REST Search as a separate resource bucket, or end-to-end queue wake / Apply execution. Keep credential and operation boundaries separate.


### Preview-triggered queue drain — five successful scan samples (2026-12-23)

Five successful `gateway.queue.scan/default` runs processed the durable request markers created by the five Preview requests #13791–#13795. The first was the direct Preview wake; the next four were serialized queue-continuation scans. All five completed their `discover` job successfully.

| Queue scan run | API usage artifact | Installation REST Core calls | Job-token Search calls | Operation elapsed (ms) | Runner wait (s) | Discover job (s) |
|---:|---:|---:|---:|---:|---:|---:|
| 51375807814 | 17679932988 | 3 | 7 | 8,274 | 8 | 25 |
| 51375942309 | 17679908567 | 3 | 7 | 7,923 | 6 | 31 |
| 51376085808 | 17679314618 | 3 | 7 | 9,126 | 8 | 33 |
| 51376233322 | 17681331145 | 7 | 7 | 13,444 | 19 | 41 |
| 51376449285 | 17679763614 | 7 | 7 | 15,230 | 20 | 44 |

For this five-run queue-scan population, operation elapsed p50/p95 is **9,126 / 15,230 ms**, runner wait p50/p95 is **8 / 20 s**, and discover-job duration p50/p95 is **33 / 44 s**. The installation-credential REST Core cost sample values are **3, 3, 3, 7, 7** (p50/p95 **3 / 7**). The seven Search calls in each artifact use `job_token`, not the App installation credential; they are not installation Search evidence. Other job-token REST Core operations and 4xx lookups remain separately visible in the raw artifacts.

### Direct Preview wake cancellation outcome

The five Preview runs each attempted a direct `gateway-inbox-queue.yml` dispatch. Direct queue runs were #51375807814 (success), #51375805469 (cancelled), #51375887929 (cancelled), #51375900466 (cancelled), and #51375882970 (cancelled). The four cancelled runs had no discover job. The durable markers were subsequently processed by the successful continuation scans listed above. Thus this sample set qualifies the queue-drain scan population and demonstrates cancellation/coalescing recovery; it does **not** provide five successful direct Preview wake executions or five direct wake-to-start latency measurements.


### App-installation GraphQL Points — five live read-only samples (2026-12-23)

Five independent GH-004 `graphql.request/query` Apply executions completed successfully and emitted read-back-verified schema-v4 artifacts. Each made one App-installation GraphQL request, each provider response reported cost=1 Point, and each also made one separate App-installation REST Core repository read. Keep those two resource buckets separate.

| Apply run | Source Issue | Artifact | GraphQL elapsed (ms) | GraphQL cost | Runner wait (s) | Execute duration (s) |
|---:|---:|---:|---:|---:|---:|---:|
| 51383818752 | 13821 | 17685520611 | 361 | 1 | 441 | 27 |
| 51385819274 | 13822 | 17685337145 | 385 | 1 | 340 | 26 |
| 51387208242 | 13823 | 17685467415 | 253 | 1 | 301 | 25 |
| 51388872167 | 13824 | 17686947449 | 339 | 1 | 247 | 24 |
| 51390735148 | 13825 | 17687471416 | 310 | 1 | 198 | 22 |

The five-run GraphQL request elapsed p50/p95 is **339 / 385 ms**; cost p50/p95 is **1 / 1 Point**. Execute runner wait p50/p95 is **301 / 441 s**, and execute duration p50/p95 is **25 / 27 s**. All five exact Apply runs and their execute jobs succeeded. The five rate-limit snapshots show cumulative GraphQL remaining values 5648, 5647, 5646, 5645, and 5644; these are not per-operation deltas and must not be subtracted across runs.

### App-installation Upload — five live successful samples (2026-12-23)

Five GH-008 `rest.releases.asset_upload/default` Apply executions uploaded tiny JSON probe assets to the existing temporary draft release #473250083. Every Apply succeeded, returned HTTP 201, and verified the remote asset digest by read-back. The draft release was not published.

| Apply run | Source Issue | Artifact | Upload POST elapsed (ms) | Full operation elapsed (ms) | Runner wait (s) | Execute duration (s) |
|---:|---:|---:|---:|---:|---:|---:|
| 51392220620 | 13831 | 17688342505 | 867 | 1,795 | 225 | 31 |
| 51382586008 | 13832 | 17684462811 | 901 | 1,781 | 505 | 24 |
| 51393497813 | 13833 | 17688657499 | 887 | 1,608 | 105 | 22 |
| 51393741020 | 13834 | 17689420984 | 906 | 1,637 | 312 | 25 |
| 51394371127 | 13835 | 17686759964 | 840 | 1,989 | 225 | 21 |

Upload POST elapsed p50/p95 is **887 / 906 ms**; full operation elapsed p50/p95 is **1,781 / 1,989 ms**. Execute runner wait p50/p95 is **225 / 505 s**; execute duration p50/p95 is **24 / 31 s**. Each artifact identifies one installation upload request and separate REST Core reads. However, the upload group's `rate_limit_resource` is `unknown` in all five artifacts. This qualifies five successful Upload operation observations, **not** a measured Upload quota/headroom budget. Do not map the Upload operation to REST Core or infer a separate numeric upload reserve from these records.

### Resource-bucket acceptance boundary after these samples

- App-installation GraphQL Points query: n=5 comparable successful operation samples; cost 1 Point each.
- App-installation Search: the existing successful GH-005 mutation population has n=6 Search observations (and the broader GH-005 attempt ledger includes rejects); retain that exact operation/credential scope.
- Upload: n=5 successful operation observations and remote digest read-back; provider rate-limit resource remains unknown, so Upload headroom is still unqualified.
- Secondary limits: no naturally observed, comparable secondary-limit rejection/cooldown sample was present in these ten artifacts. Do not manufacture one by exhausting production quotas; keep the secondary cooldown/reserve unconfigured until a legitimate provider response supplies retry-after evidence.

These samples improve operation-cost evidence but do not complete the entire installation resource-budget matrix or authorize Production Admission.


### Gateway Apply → target workflow execution → Target CI — five live samples (2026-12-23)

Five unique Gateway requests (#13938–#13942) passed Preview, were durably admitted, and dispatched the protected read-only `gateway-target-lifecycle-smoke.yml` workflow on the same repository's `main` ref. Each target workflow validated the injected request ID, source Issue number, authenticated requester ID, and requester login. All five target CI runs completed successfully and were reconciled by the lifecycle observer as `target_succeeded`.

| Source Issue | Apply run | Target CI run | Apply execute runner wait (s) | Apply execute duration (s) | Apply-start → target-run start (s) | Target CI runner wait (s) | Target CI duration (s) | Result |
|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 13938 | 51401874868 | 51401976760 | 7 | 30 | 21 | 6 | 3 | target_succeeded |
| 13939 | 51401974150 | 51402079400 | 7 | 33 | 21 | 8 | 2 | target_succeeded |
| 13940 | 51402096429 | 51402194055 | 6 | 29 | 19 | 8 | 3 | target_succeeded |
| 13941 | 51402218368 | 51402310913 | 6 | 27 | 17 | 7 | 4 | target_succeeded |
| 13942 | 51402326714 | 51402425821 | 7 | 30 | 20 | 18 | 3 | target_succeeded |

For these five same-class runs:
- Apply execute runner wait p50/p95: **7 / 7 s**.
- Apply execute duration p50/p95: **30 / 33 s**.
- Apply execute start → target workflow run start p50/p95: **20 / 21 s**.
- Target CI runner wait p50/p95: **8 / 18 s**.
- Target CI job duration p50/p95: **3 / 4 s**.

### Cancellation, coalescing, and no-loss result for the five Target CI requests

Four early per-request Apply-queue wake runs were cancelled by the shared serialized queue concurrency path (#51401789564, #51401790408, #51401796436, #51401859270). The five durable queue records were retained. The successful serialized Apply executions listed above later dispatched each unique request exactly once; each target workflow completed and the lifecycle observer wrote `target_succeeded`. The queue completion scans also completed successfully. This is a bounded five-request no-loss/cancellation-recovery observation, not a 100-request live throughput test or a proof for every crash/failure interleaving.

The target fixture is intentionally a read-only smoke workflow on Gateway's own `main` branch. It qualifies the Gateway Apply/dispatch/reconciliation and Target CI runner path; it does not substitute for five independent application-repository Bootstrap/Apply workload classes. The 100/minute test remains a deterministic policy simulation, not live provider load. Keep production admission disabled.


### Post-probe installation resource observer — 2026-12-23 18:08 UTC

The manual, read-only admission observer [run #51402526596](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/51402526596) published artifact #17691609286 after the five GraphQL and five Upload Apply samples. It considered 98 schema-v4 usage artifacts: 98 valid, zero invalid, zero stale/future cost artifacts, and 120 stale rate-limit snapshots excluded by the explicit 900-second freshness window.

| Operation / variant | Resource | Comparable samples | p50 cost | p95 cost | Status |
|---|---|---:|---:|---:|---|
| `graphql.request/query` | GraphQL Points | 5 | 1 | 1 | Ready |
| `rest.refs.delete/default` | Search | 20 | 2 | 2 | Ready |
| `rest.releases.asset_upload/default` | Upload | 5 | 1 | 1 | Ready |
| `rest.releases.asset_upload/default` | REST Core | 5 | 3 | 3 | Ready |
| `workflow.dispatch/default` | REST Core | 24 | 8 | 8 | Ready |
| `gateway.instance.qualify/default` | REST Core | 20 | 9 | 9 | Ready |
| `rest.refs.delete/default` | REST Core | 32 | 27 | 57 | Ready |

The only fresh installation resource-budget snapshot surviving the 900-second window was REST Core with **4,985 remaining units**. No fresh Search, GraphQL Points, or Upload budget snapshot was published. The observer returned `secondary_cooldown_until_epoch=null`; no Secondary-limit retry-after sample was available. The artifact records `policy_configured=false` and `shadow_decisions_enabled=false`.

Interpretation: operation-cost estimates for GraphQL Points, Search, and Upload now meet the five-sample threshold, but live per-resource headroom snapshots remain incomplete. A cost distribution is not a quota snapshot. Do not invent resource reserves, treat cumulative remaining values as per-run deltas, or enable Production Admission from this report.


### Additional sequential direct Preview wake sample — 2026-12-23 18:17 UTC

A serial read-only GH-012 request (#13964, `rest.repository.metadata.get`) provides one additional successful direct Preview-to-queue wake sample, distinct from the earlier five-scan batch:
- Preview run #51403941809: preview job runner wait **151 s**, execution **10 s**, conclusion success.
- Direct Preview-triggered queue scan #51404454667: discover runner wait **9 s**, execution **29 s**, conclusion success.
- Preview workflow creation to direct queue-run creation: **147 s**.
- The first per-request Apply wake run #51404498445 was cancelled by the shared concurrency path; the durable record remained and continuation Apply run #51404569963 completed successfully, returning GH-012 metadata. The source Issue #13964 was closed after successful result reconciliation.

This adds one completed direct-wake observation (two successful direct wakes total across the earlier batch and this serial sample). It does not satisfy the five-successful-direct-wake threshold. The four cancelled direct wake attempts in the earlier batch remain cancellations, not successes; do not count continuation scans as direct Preview wakes.


### Root-cause attribution for the idle observer samples

A read-only live inventory of the two discovery indexes established the source of the 40 GraphQL calls:

- `gateway-target-run`: 0 matching issues.
- `gateway-manual-review`: 200 matching issues across two REST pages; all 200 were closed.
- All 200 manual-review issue bodies were inspected. None contained a `workflow.run.cancel` request envelope; 7 contained other Gateway request envelopes and 193 were legacy/non-envelope bodies.
- The discovery implementation nevertheless fetched comments for all 200 manual-review issues. At five issues per GraphQL batch, that caused the 40 GraphQL requests measured above. The `observe` job was skipped because none of the comments produced an authenticated unconfirmed-cancel candidate.

The safe optimization filters manual-review issues by the exact request envelope and `workflow.run.cancel` operation before comment retrieval. The existing `validate_unconfirmed_cancel_result` remains the authorization boundary, and closed cancellation issues remain eligible. The implementation and regression tests were merged in PR #13740 (merge commit `82da6e5d1deae630ac42313b5f43892446aac9a1`), tracked by Issue #13735. This attribution supersedes any assumption that the 40-call cost came from the `gateway-target-run` index.


### First post-prefilter live read-back — 2026-12-23

After PR #13740 merged (commit `82da6e5d1deae630ac42313b5f43892446aac9a1`), observer run [#51367894977](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/51367894977) completed its `discover` job successfully and produced artifact #17677063097. This run had one legitimate target lifecycle candidate (Gateway Issue #13739), so it is not an idle/no-candidate sample.

| Stage | Artifact | API attempts | GraphQL | REST Core | Elapsed |
|---|---:|---:|---:|---:|---:|
| Discover | 17677063097 | 5 | 1 call / 1 point | 4 calls | 5,558 ms |
| Verify | 17678251077 | 2 | 0 | 2 calls | 807 ms |
| Observe | 17678251077 | 13 | 0 | 13 calls | 6,508 ms |

All recorded calls were 2xx. The target `observe` matrix job #158705111374 completed successfully, and Gateway Issue #13739 is now closed. The discovery pass performed one GraphQL comment batch for the one target lifecycle candidate and did not perform the former 40 GraphQL batches over the 200 closed manual-review issues. Compared with the five pre-change idle samples, the discovery GraphQL count fell from 40 to 1 (97.5% fewer) and total discovery API attempts fell from 44 to 5 (88.6% fewer). Because this post-change run had one real candidate, report it as a bounded live validation of the filter rather than as an exact idle-to-idle benchmark or a general production percentile.


## 2026-12-24 live evidence refresh

This section records additional protected Gateway observations gathered after the prior baseline. These are separate live populations; they must not be conflated with deterministic simulations or used to claim the still-unrun 100 requests/minute acceptance.

### Installation-resource observer

- Observer workflow run: [#51560169981](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/51560169981)
- Sanitized artifact: `gateway-admission-observations-51560169981` (artifact ID `17756924532`)
- Inventory: 99 schema-v4 usage artifacts considered; 99 valid; zero invalid, stale-cost, or future-cost records.
- GH-004 GraphQL query: GraphQL Points n=5, p50/p95 1/1; separate REST Core n=5, p50/p95 1/1.
- GH-008 Release asset upload: Upload n=5, p50/p95 1/1; separate REST Core n=5, p50/p95 3/3.
- `workflow.dispatch/default`: REST Core n=13, p50/p95 8/8.
- GH-005 `refs.delete`: REST Core n=52, p50/p95 19/70; Search n=24, p50/p95 2/2.

At observer time (09:56:56Z), fresh installation snapshots reported GraphQL Points 5,636 remaining (reset 10:28:29Z) and REST Core 4,690 remaining (reset 10:24:53Z). Search reported 28 remaining, but its reset (09:55:20Z) had already passed. No fresh Upload or Secondary snapshot was present.

The artifact explicitly reports `policy_configured=false` and `shadow_decisions_enabled=false`. These measurements improve operation-cost coverage but do not authorize a production admission policy or any global in-flight/reservation values.

### Five-iteration same-cohort comment-read benchmark

The read-only queue comment benchmark completed successfully on main:

- Workflow run: [#49212604931](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/49212604931), completed 2026-12-14.
- Cohort: 56 closed historical Gateway request Issues; iterations: 5.
- Parity mismatches: 0; GraphQL errors: 0; rate-limit responses: 0.
- Comment-read request reduction: 78.57% for bounded GraphQL batching versus REST comment pagination on the same cohort.
- Artifact: `gateway-queue-comment-benchmark-49212604931` (702 bytes; SHA-256 `3fc0a305f402714b1847e970bd993d0b98e38dee0330eb9cb8fdece74f0188a4`).
- Diagnostics contain comment IDs and hashes only; comment bodies are not emitted.

This provides the five-iteration before/after API-demand comparison for the queue comment polling path. It does not substitute for direct Preview-wake queue-age or continuation-delay measurements; keep those populations separate.

### Ten queue-discover/continuation observations (not direct Preview wake samples)

Ten queue workflow runs (n=10) were captured. Their run names show one request-originated run (`gateway-20261224-capacity-upload-07`, Issue #14571) and nine `queue-drain-<run-id>` continuation runs. All ten discover jobs succeeded. This is a valid queue-discover runner-wait/execution population, but it is **not** ten distinct direct Preview wake executions or ten safe probe Issues.

At the 2026-12-24 snapshot, the direct Preview wake population had two successful executions (#51375807814 and #51404454667) and four cancelled executions (#51375805469, #51375887929, #51375900466, and #51375882970). The 2026-12-26 refresh below supersedes that historical count: five successful direct wakes and six cancelled direct attempts. Continuation scans remain a separate population and must not be counted as direct Preview wakes.

| Queue run / discover job | Runner wait | Execution |
|---|---:|---:|
| 51557440605 / 159344078414 | 6 s | 29 s |
| 51557535287 / 159344406201 | 7 s | 23 s |
| 51558523534 / 159347667135 | 10 s | 26 s |
| 51558619590 / 159348017122 | 24 s | 36 s |
| 51558790167 / 159348592450 | 6 s | 39 s |
| 51558913608 / 159349014141 | 8 s | 35 s |
| 51559032668 / 159349410490 | 20 s | 36 s |
| 51559183625 / 159349933727 | 7 s | 28 s |
| 51559281520 / 159350263160 | 8 s | 27 s |
| 51559387637 / 159350600254 | 6 s | 24 s |

For n=10, median runner wait is 7.5 s (nearest-rank p50 7 s; p95 24 s). Median discover execution is 28.5 s (nearest-rank p50 28 s; p95 39 s). These timings describe the queue-discover/continuation population only; they are not direct Preview-wake latency or target-CI timings and do not provide a before/after polling-demand comparison.

### Five repeated-target target-CI observations

Five unique durable requests (#14594–#14598) targeted the same Gateway repository and dispatched only the existing read-only `.github/workflows/gateway-target-lifecycle-smoke.yml`. All five source Issues were reconciled to `target_succeeded`. The target job intervals were strictly sequential and did not overlap.

| Target run / job | Created (UTC) | Started (UTC) | Completed (UTC) | Runner wait | Execution |
|---|---|---|---|---:|---:|
| 51561074884 / 159356200333 | 10:00:47 | 10:00:55 | 10:00:59 | 8 s | 4 s |
| 51561203949 / 159356655074 | 10:01:34 | 10:01:42 | 10:01:45 | 8 s | 3 s |
| 51561298601 / 159356938371 | 10:02:05 | 10:02:12 | 10:02:15 | 7 s | 3 s |
| 51561404230 / 159357294743 | 10:02:43 | 10:02:50 | 10:02:53 | 7 s | 3 s |
| 51561501531 / 159357616347 | 10:03:16 | 10:03:25 | 10:03:30 | 9 s | 5 s |

Repeated-target target-CI runner wait p50/p95 (nearest rank) is 8/9 s; execution p50/p95 is 3/5 s. This is a safe n=5 repeated-target sample, not the 100/minute repeated-target workload or a 100-distinct-target portfolio.

### Bootstrap Preview attempt and limitation

Five read-only GH-021 Bootstrap adoption Preview requests were attempted against five installed public application repositories (#14604, #14605, #14606, #14608, #14609), using pinned source commit `f15d9003f51495a3998a972b7306a77f71852492`. Each failed at stage `bootstrap_preview` with non-retryable `ValueError: too many values to unpack (expected 2)` and `writes_performed=false`. Each was reconciled as `NO_REACHABLE_CHANGE` with mutation_count 0; no target mutation or replay occurred.

These five failures are not valid Bootstrap Preview cost samples and do not satisfy the Bootstrap/Apply workload population. Gateway lifecycle and reconciliation handling for this read-only terminal failure was corrected in merged PRs #14613 and #14617; the underlying Preview exception remains unresolved.

### Remaining acceptance gaps

- No live 100 requests/minute run was attempted. The installed Gateway App exposed 33 owner repositories at the time, and no explicitly disposable 100-target public fixture portfolio was available.
- The five-iteration same-cohort comment-polling before/after API-demand comparison is complete (run #49212604931: 56 closed requests, five iterations, zero parity mismatches, zero GraphQL errors, zero rate-limit responses, and 78.57% fewer comment reads). This qualifies comment-read demand only; it does not establish a 100 requests/minute or mixed-workload capacity ceiling.
- Scope-expanded read-only Bootstrap consumer Preview #51866493149 completed successfully: 20 eligible, 8 preview-ready, 12 deferred, 0 failed, 0 legacy; no Apply or repository writes. This closes only the Preview diagnostic sample, not the Apply/qualification/mixed/target-CI workload matrix.
- GH-028 produced five fresh installation snapshots for Core, Search, and GraphQL Points (#16713, #16718–#16721; sanitized artifacts 17880153786, 17880459701, 17881288154, 17881905422, and 17880764835). Search remained 30/30 and GraphQL 12,096–12,101/12,300 across the five observations. No generic release-asset Upload budget or Secondary budget is exposed by `GET /rate_limit`; do not treat `code_scanning_upload` as release-asset Upload or deliberately induce a secondary limit.
- No complete failure-injection population for cancellation races, worker crashes, or scheduled-recovery independence has been added here.
- Admission policy and shadow decisions remain disabled. This evidence does not justify changing production concurrency or reservation settings.


## 2026-12-26 direct Preview-wake and continuation refresh

This refresh closes the direct Preview-wake population gap for the narrow queue-wake class. A direct wake is counted only when its Preview-triggered queue-discover run actually started and completed successfully. Cancelled wake runs with no discover job are not counted; their durable queue records are measured separately under continuation recovery.

Queue age is measured from the durable queue marker's `retry_at` to the discover job's `started_at`. Runner wait is queue-run `created_at` to discover-job `started_at`. Preview-to-wake delay is Preview-run `created_at` to direct queue-run `created_at`. API counts and elapsed values come from the read-back-verified `gateway-queue-api-usage` artifacts.

| Request | Preview run | Direct queue run / discover job | Preview → queue creation | Queue age | Runner wait | Discover execution | API artifact | API requests / elapsed | Target outcome |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| #13791 | #51375703550 | #51375807814 / 158732447428 | 30 s | 18 s | 14 s | 25 s | 17679932988 | 14 / 8,274 ms | target_succeeded (#51376143734) |
| #13964 | #51403941809 | #51404454667 / 158832117756 | 147 s | 4 s | 14 s | 29 s | 17692204830 | 16 / 8,822 ms | GH-012 metadata read succeeded (#51404569963) |
| #16683 | #51864408199 | #51864959555 / 160348455459 | 284 s | 91 s | 88 s | 27 s | 17878829388 | 16 / 7,891 ms | target preflight rejected the workflow-basename mismatch; no ref mutation |
| #16692 | #51866179517 | #51866263704 / 160352616377 | 46 s | 17 s | 15 s | 19 s | 17880067025 | 14 / 5,348 ms | GH-020 update-branch verified, behind_by=0 |
| #16696 | #51866751355 | #51866763702 / 160354215609 | 7 s | ~0 s (1 s timestamp skew) | 8 s | 27 s | 17879502648 | 15 / 8,748 ms | GH-005 batch #51866859919 deleted two refs; the remaining ref was rejected and then deleted_verified by explicit DISCARD batch #51867604533; all three stale refs are now gone |

For the five successful direct wakes (n=5), nearest-rank p50/p95 are:
- Preview-to-queue creation: **46 / 284 s**.
- Queue age: **17 / 91 s**.
- Discover runner wait: **14 / 88 s**.
- Discover execution: **27 / 29 s**.
- Queue API attempts: **15 / 16**.
- Queue API elapsed: **8,274 / 8,822 ms**.

All five queue API artifacts show no secondary-rate-limit response. Each contains one expected 4xx branch-list observation; the remaining measured requests are 2xx. These are queue-discover API observations, not target-workflow API cost or a live throughput test. The five-iteration comment-polling demand comparison remains the separate run #49212604931 described above.

The successful direct-wake population is now #51375807814, #51404454667, #51864959555, #51866263704, and #51866763702. The full direct-wake attempt population also includes six cancelled runs: #51375805469, #51375887929, #51375900466, #51375882970, #51865706522, and #51866296631. All six cancellations had no discover job; their durable markers were recovered by serialized continuation scans.

### Cancellation and continuation recovery

| Request | Cancelled direct wake | Continuation queue run / discover job | Cancel → continuation creation | Continuation runner wait | Continuation execution | Apply executor | Target outcome |
|---:|---:|---:|---:|---:|---:|---:|---|
| #16691 | #51865706522 | #51865864972 / 160351364408 | 87 s | 66 s | 23 s | #51865857900: 148 s wait, 28 s execution | target #51866157496 rejected stale authorization SHA; `mutation_attempted=false` |
| #16693 | #51866296631 | #51866316231 / 160352804430 | 12 s | 34 s | 26 s | #51866409932: 25 s wait, 33 s execution | Bootstrap Preview #51866493149 completed successfully at 2026-12-26T00:13:54Z; its source marker initially remained `dispatching`; after observer fix PR #16717 merged, the scheduled observer read back the exact target run and reconciled the marker to `target_succeeded` at 2026-12-26T00:16:49Z. No redispatch occurred |

The two cancellation cases demonstrate durable-marker recovery without blind replay. They are continuation observations, not direct-wake successes. The first target failed closed on a stale default-branch SHA before any ref mutation; the second target was a read-only Bootstrap Preview that completed successfully; PR #16717 fixed dispatching-marker discovery, and the observer reconciled its terminal result without redispatch.

The direct Preview-wake and five-iteration API-demand criteria tracked by Issue #9900 are now evidenced. This does not close the broader capacity matrix: 100 requests/minute, a distinct-target portfolio, mixed read/write workload, fresh Upload/Secondary budget snapshots, and the full failure-injection matrix remain separate acceptance gaps.


## 2026-12-26 installation rate-limit snapshot series (GH-028)

Five read-only Gateway requests used the merged `rest.rate_limit.get` operation with an App installation token and `metadata:read` for target identity preflight. Each result independently required and returned the Core, Search, and GraphQL resource buckets. The snapshot times below are the exact `generated_at_epoch` values from the read-back-verified API-usage artifacts.

| Sample | Captured at (UTC) | Gateway request | Result run | API-usage artifact | Core limit / remaining / used | Search limit / remaining | GraphQL limit / remaining |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | 00:16:03 | #16713 | #51869493790 | 17880153786 | 12,300 / 11,848 / 452 | 30 / 30 | 12,300 / 12,101 |
| 2 | 00:20:14 | #16718 | #51869949881 | 17880459701 | 12,300 / 11,761 / 539 | 30 / 30 | 12,300 / 12,096 |
| 3 | 00:21:03 | #16719 | #51870044043 | 17881288154 | 12,300 / 11,737 / 563 | 30 / 30 | 12,300 / 12,096 |
| 4 | 00:21:33 | #16720 | #51870097375 | 17881905422 | 12,300 / 11,728 / 572 | 30 / 30 | 12,300 / 12,096 |
| 5 | 00:21:57 | #16721 | #51870148442 | 17880764835 | 12,300 / 11,715 / 585 | 30 / 30 | 12,300 / 12,096 |

The fifth row's API-usage artifact is **17880764835**. The Core reset was `2026-12-26T00:59:33Z` for all five samples; GraphQL reset was `2026-12-26T01:09:07Z`. Search reset timestamps advanced with the minute window; all five snapshots reported the full 30/30 Search budget. Across the series, Core remaining ranged from 11,715 to 11,848, and GraphQL remaining ranged from 12,096 to 12,101.

Each artifact records two successful REST GET observations (target repository identity preflight and the `/rate_limit` snapshot), total elapsed time 479–733 ms, and `secondary_rate_limit=false`. The response body provides the separate Core/Search/GraphQL budgets; the API-usage artifacts record the request-header resource class. GitHub documents `GET /rate_limit` as exempt from the primary rate limit, so do not interpret its Core response header as a quota decrement; the target identity preflight remains a normal Core request.

These are five comparable budget snapshots, not throughput or 100-requests/minute acceptance evidence. Remaining values are cumulative provider snapshots; do not subtract them or attribute changes to a particular operation without identical installation identity and reset-window evidence.

The endpoint does not expose a generic release-asset Upload budget or a Secondary rate-limit budget. The returned `code_scanning_upload` resource is not a release-asset Upload budget. Upload headroom can only be recorded from a legitimate upload response with an attributable provider resource; Secondary-limit evidence can only be recorded from a natural provider response. No quota exhaustion or synthetic secondary-limit event was attempted.

## 2026-12-26 live read-only repository metadata workload (GH-012)

Five completed Gateway GH-012 `rest.repository.metadata.get/default` executions provide a comparable read-heavy installation-credential sample (n=5). Each logical operation made one REST Core GET, observed cost 1, known-cost count 1, and returned 2xx. The downloaded artifacts were independently read and their SHA-256 digests matched the GitHub artifact digests.

| Source Issue | Apply run | Artifact ID | Artifact SHA-256 | Sample time (UTC) | API elapsed (ms) | REST Core remaining / limit |
|---:|---:|---:|---|---|---:|---:|
| #16905 | [#51916532442](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/51916532442) | 17899771345 | `e96b1c60f6e76c42fd5873100aa2beb31e936e69b717c37ddafec6666701f410` | 07:37:57 | 354 | 11,998 / 12,300 |
| #16906 | [#51916534102](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/51916534102) | 17900046485 | `6f70b1c5622df80a1ab32a3d4852e868f01ad59cc0881f9b44e77bc37b9d2f80` | 07:38:13 | 373 | 11,989 / 12,300 |
| #16908 | [#51916537631](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/51916537631) | 17899558896 | `859eed0e364ba31a5a45f595347d6281f57bdad029f6825839bc3ffa1fdfae8b` | 07:38:27 | 239 | 11,973 / 12,300 |
| #16907 | [#51916535815](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/51916535815) | 17900060563 | `cab69f3e4a50b7f8b216baefd78aa9f5eddf91da629a74a20fabdb9b7d070305` | 07:38:30 | 428 | 11,970 / 12,300 |
| #16909 | [#51916539345](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/51916539345) | 17899682699 | `bfcb5c3e5cf344a062e377668c559d3660ca01915e598f311f69e9010e8a2564` | 07:38:44 | 469 | 11,966 / 12,300 |

Nearest-rank API elapsed p50/p95 is **373/469 ms**. All five observations use the same installation credential class, REST Core resource, normalized `repository` route family, `GET` method, and operation variant. The five rate-limit remaining values are cumulative provider snapshots from the same reset window; do not subtract them or attribute the difference to these five operations. Each artifact records `secondary_rate_limit=false`.

Runner wait and job execution are deliberately **not reported** in this sample table: the workflow-job listing wrapper did not expose exact `created_at`/`started_at` timestamps. The corresponding read-only `workflow.run.get` requests (#17109–#17113) were submitted to recover exact run timestamps; until their results are independently read back, this population qualifies API cost only, not runner-wait percentiles.

### Live 100-target read-only ingress rehearsal

The complete GH-023 inventory returned 162 public, active repositories installed in the Gateway App; pagination was exhausted and no private repositories were returned. A second clean cohort of 100 distinct targets used only `rest.repository.metadata.get` and no target writes (source Issues #17008–#17107; request IDs `capacity100-fast-20261226-0001..0100`). Its issue creation timestamps span **07:40:05–07:42:35 UTC (150 seconds)**, so it is a live 100-target read-only rehearsal but **not** the required 100-requests/minute acceptance. The initial rehearsal also exposed two duplicate request-ID rejections; both were terminally rejected and a fresh ID was used for the missing target. No public fixture repositories were created.

Do not infer accepted/completed throughput, no-loss reconciliation, or target terminal success from issue creation alone. The 200 read-only requests and their queued Preview/Apply runs remain subject to exact terminal reconciliation; pending runner jobs are censored observations, not completed waits. The repeated-target cohort, write/Apply/Bootstrap/instance-qualification/mixed populations, and cancellation/crash/ambiguous-read-back failure-injection evidence remain separate open acceptance work. Production admission and shadow decisions remain disabled.

## 2026-12-26 live queue scan profile and label-cleanup optimization

Queue scan [#51919342728](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/51919342728) ran under the 200-request read-only load:

- 124 Issues scanned; 119 queued/due requests observed; 5 selected (the unchanged per-scan bound).
- Scan runtime: 54,055 ms; oldest queued, due, and selected wait: 1,582 seconds.
- 92 API calls: 47 reads and 45 mutations; 17 mutations accepted and 28 rejected. There were 29 handled HTTP errors, zero rate-limit responses, zero transport errors, and zero unhandled API errors.
- GraphQL comment loading used 25 batches / 25 points with no fallback.

The scan exposed avoidable label-cleanup traffic: terminal closure attempted to delete all four Gateway labels regardless of the labels actually present, and callers repeated the `gateway-request` deletion after the shared close helper. The implementation in the linked PR now passes the observed Issue label inventory into terminal closure, deletes only labels present in that inventory, and removes the duplicate caller-side deletions. The Apply validation-failure path receives the same label inventory in its queued request payload.

This is a correctness-preserving API-call reduction. It does **not** raise the per-scan batch limit, relax per-target serialization, or claim 100 requests/minute. The live queue-age warning remains open until post-merge measurements show a sustained improvement and the full capacity acceptance matrix passes.

## 2026-12-26 post-merge queue scan and second optimization

Queue scan [#51920864836](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/51920864836), using the label-aware terminal-close implementation from PR #17120, observed 48 Issues, 43 queued/due requests, and 5 selected. Runtime was 31,478 ms; the oldest queued/due/selected wait was 2,268 seconds. It made 60 API calls (31 reads, 29 mutations), with 17 accepted and 12 rejected mutations; 13 HTTP errors were handled, with zero rate-limit or transport errors. GraphQL comment loading used 10 batches.

The API-usage artifact still showed 12 DELETE/4xx calls. Inspection found two remaining terminal-record cleanup loops that removed Gateway/manual-review labels without checking the observed Issue label inventory. This PR guards those loops, including the closed manual-review archive path.

The same scan used 10 GraphQL batches for 48 Issues because each query was limited to five Issues and 50 comments per Issue. This PR changes the bounded read window to ten Issues by twenty comments. If an Issue has older comment history (`hasPreviousPage`), the existing complete REST pagination fallback remains authoritative; the 1 MiB GraphQL response safety limit remains unchanged.

The global per-scan Apply limit remains five and per-target serialization is unchanged. These changes reduce unnecessary API traffic and bounded-read overhead; they do not establish 100 requests/minute. Queue age and sustainable throughput must be remeasured after merge.

## 2026-12-27 bounded queue-throughput controls

The queue now exposes explicit manual-dispatch overrides for controlled read-only capacity acceptance:

- `queue_max_batch`: 1–100 independent target requests admitted per scan; default **5**.
- `dispatch_max_workers`: 1–20 concurrent workflow-dispatch API calls; default **1**.
- Both values are validated as bounded positive integers, propagated through every serialized queue continuation, and recorded in queue scan and dispatch summaries.
- Independent targets may be dispatched concurrently, while the existing one-request-per-target reservation, durable lease, idempotency, and reconciliation rules remain in force.
- A dispatch transport/HTTP failure is marked ambiguous and must be reconciled by request ID before retry; it is not silently replayed.

Scheduled and issue-triggered production scans retain the conservative **batch=5 / dispatch_workers=1** defaults. Higher values are only for an explicitly dispatched, controlled read-only acceptance cohort. This does not enable the admission shadow policy, change production concurrency defaults, authorize target writes, or constitute capacity evidence by itself.


## Post-merge active-queue observations — PR #17685 (2026-12-27)

PR [#17685](https://github.com/mojtaba-arvin/github-agent-gateway/pull/17685) merged at `2026-12-27T06:09:06Z`. The following production `active_queue` scans were read back from their workflow logs and sanitized `gateway-queue-api-usage` artifacts. Pre-merge samples are limited to three comparable active-queue runs; orphan-reconciliation runs are intentionally excluded.

### Comparable samples

| Phase | Workflow run | Scan elapsed | API calls | Actions read calls | Oldest queued age | Runner wait |
|---|---:|---:|---:|---:|---:|---:|
| Before | [#52032571890](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52032571890) | 5,965 ms | 13 | 2 | 0 s | 8 s |
| Before | [#52008283719](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52008283719) | 4,545 ms | 13 | 2 | 0 s | 6 s |
| Before | [#51982825502](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/51982825502) | 4,936 ms | 15 | 2 | 0 s | 67 s |
| After | [#52069594354](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52069594354) | 517 ms | 1 | 0 | 0 s | 7 s |
| After | [#52118972888](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52118972888) | 2,095 ms | 3 | 0 | 30 s | 9 s |
| After | [#52130355491](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52130355491) | 2,353 ms | 3 | 0 | 63 s | 150 s |
| After | [#52130462881](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52130462881) | 3,605 ms | 3 | 0 | 130 s | 200 s |
| After | [#52130710161](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52130710161) | 630 ms | 2 | 0 | 0 s | 159 s |

### Findings

- Median active-scan API calls fell from **13** before the change to **3** after it (76.9% lower); the post-merge mean was 2.4 calls. The two report-only Actions inventory reads present in every pre-merge sample are absent from all five post-merge samples.
- Median scan execution fell from **4,936 ms** to **2,095 ms** (57.6% lower). All five post-merge scans completed with zero API errors, zero transport errors and zero manual-review cases.
- The two scheduled post-merge samples kept oldest queued age at 0–30 seconds. Three queue-continuation samples recorded 63–130 seconds of oldest queued age while waiting 150–200 seconds for a hosted runner. This separates runner scheduling delay from the shorter queue-scan critical path; it does **not** establish that hosted-runner queue age has improved.
- One request was deferred because another request for the same target was already in the current batch. The queue preserved per-target serialization; no duplicate dispatch, ambiguous replay, lost request or same-target overlap was observed.
- The observed production settings remained batch=5 and dispatch workers=1. These samples validate scan-cost reduction only; they do not qualify the staged 10/2 or 20/4 profiles for production and do not claim 100 requests/minute.

The controlled 100/minute capacity decision remains owned by #13643, coordinated by #13790, with baseline gaps tracked in #9898. Runner wait remains an external capacity variable and must be measured separately from scan execution.

## First controlled live 100-distinct-target read cohort — 2026-12-27

Batch #18110 executed one read-only `rest.repository.metadata.get` request for each of 100 distinct public repositories. Workflow run [#52145873555](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52145873555) completed on attempt 2 after the failed artifact-readback job alone was rerun; the four successful target-shard jobs and successful finalizer were reused, not re-executed. Finalization artifact [#17990946026](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52145873555/artifacts/17990946026) was independently read back and verified. Its report SHA-256 is `1a4ed0f5854f8e63494ef05b547c2e4bd5f7a23e5af34ff957024fd607d2d85c`.

| Measure | Observed value |
|---|---:|
| Logical target requests | 100 |
| Succeeded / failed / unresolved | 100 / 0 / 0 |
| API usage snapshots | 100 / 100; telemetry complete |
| Aggregate API elapsed | 42,094 ms |
| Admission timestamp | 2026-12-27 17:19:22 UTC |
| First target shard started | 2026-12-27 17:34:51 UTC |
| Last target shard completed | 2026-12-27 17:35:50 UTC |
| Terminal state read-back | 2026-12-27 17:36:18.709 UTC |
| Admission-to-terminal elapsed | 1,016,709 ms |
| Formal end-to-end observed rate | 5.9 logical requests/minute |
| Capacity qualification | **False** — `END_TO_END_RATE_BELOW_100_PER_MINUTE` |

The target-shard execution window was approximately 59 seconds, but the batch waited about 15 minutes between durable admission and the first target shard. The formal end-to-end metric intentionally includes that queue/dispatch delay and the terminal-state read-back; the shorter shard window and aggregate API elapsed are not substitutes for end-to-end throughput. The report records no secondary-rate-limit signal.

This is one completed read-heavy, distinct-target observation (n=1), not a five-sample population. It does not complete the repeated-target workload, does not prove sustainable 100/minute ingress, and does not justify production admission, concurrency, reservation, or retry defaults. Keep #9898, #13643, and #13790 open. No target reads were replayed for the successful artifact-readback retry.


## Evidence addendum — 2026-12-28

### GH-005 successful branch deletion — request #18271

Request #18271 deleted `docs/issue-13790-batch-capacity-evidence` after the Gateway proved that the branch's two changed paths were already preserved on `main` by merged PR #18230. The operation used expected-default-branch SHA preflight (non-atomic guard), complete branch/Issue/PR/workflow inventories, merged-tree comparison, and exact post-delete ref read-back.

| Measure | Observed value |
|---|---:|
| Target workflow run | [#52228158629](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52228158629) |
| API usage artifact | #18022617406 |
| REST Core calls | 31 |
| Search calls | 2 |
| Total API calls | 33 |
| Total API elapsed | 11,296 ms (10,592 ms Core; 704 ms Search) |
| Runner wait / execution | 15 s / 22 s |
| Branch DELETE | HTTP 204, 913 ms |
| Post-delete ref read-back | HTTP 404, 234 ms |
| Content preservation | 2 changed paths preserved; no unique content discarded |
| Secondary rate limit | Not observed |

This increases the GH-005 ledger to **15 completed attempts: 7 successful mutations and 8 fail-closed rejections** (7 stale-default-SHA, 1 ref-not-found). The six-sample percentile summary above is intentionally retained as a historical snapshot; recompute percentiles only after all seven raw successful artifacts are aggregated consistently.

### Queue-drain runner wait — run #52227682486

The queue-drain workflow run [#52227682486](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52227682486) completed successfully. It was created at 04:55:39Z; the first runner log line was 05:03:27Z, giving **468 seconds (7m48s) of runner wait**, followed by about 15 seconds of execution. Its API usage artifact #18021784411 records 10 calls and 4,743 ms summed API elapsed: 2 App-installation Core calls plus 8 job-token Core calls, with no Search calls. This is a queue-drain sample, not an active-queue scan or target-worker sample; do not mix it into those populations.

### Five-worker 100-distinct-target read-only batch — Issue #18272

Batch #18272 / workflow run [#52229590918](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/52229590918) used manifest-bound `worker_count=5` and completed five shards of 20 distinct targets each. All 100 `rest.repository.metadata.get` requests succeeded; failed=0, unresolved=0, telemetry complete, and no secondary-rate-limit signal. Finalization artifact #18024170824 records manifest digest `sha256:220b4f7b68273ebe3112db52a7e482a75a462b85a8a911f3620660e1ffffd8cd` and final-result digest `sha256:7c04653097dd1657f06566e68f762eea0be071c1ba29a75ddb7416df4b88e61e`.

| Measure | Observed value |
|---|---:|
| Logical requests | 100 |
| Succeeded / failed / unresolved | 100 / 0 / 0 |
| REST Core GET calls | 100 |
| Aggregate API elapsed | 39,931 ms (sum of per-request durations, not wall-clock) |
| Core remaining / limit | 11,414 / 12,300 |
| Secondary rate limit | Not observed |
| Durable Issue created / admitted_at | 04:58:34Z |
| First target shard started | 05:12:08.860Z |
| Last target shard completed | 05:12:36.498Z |
| Finalizer started | 05:13:13.159Z |
| Terminal state read-back | 05:13:17.724Z |
| Admission-to-terminal elapsed | 883,724 ms |
| Formal end-to-end rate | 6.79 logical requests/minute |
| Worker-start-to-terminal interval | 68.864 s (87.13/minute) |
| Capacity qualification | **False** — `END_TO_END_RATE_BELOW_100_PER_MINUTE` |

The target execution itself was successful, but the batch waited more than 12 minutes from durable Issue creation to first worker start; the finalizer then began 36.66 seconds after the last shard completed. The 39,931 ms API elapsed is a sum of 100 individual HTTP durations and must not be interpreted as end-to-end wall-clock time. This is a completed capacity-failure sample, not a 100/minute pass. It was created before PR #18298 moved Batch Admission concurrency to the filtered job; repeat the cohort after the pre-merge queue drains to measure the corrected path. The four-worker production default remains unchanged.

## Evidence addendum — 2026-12-30: queue-discovery regression cohort (100e–100h)

Four fresh `parallel-experiment` envelopes (#19580–#19583), each with 25 distinct `rest.repository.metadata.get` requests (`worker_count=1`, `target_concurrency=5`), completed 100/100 read-only requests successfully. All four shard archives (25 result files each) and finalization reports were downloaded and read back; 100 distinct repositories, 100 distinct request IDs, 100/100 API-usage snapshots, zero failures, zero unresolved requests, and no secondary-rate-limit signal were verified.

| Batch / Issue | Apply run | Shard artifact / ZIP SHA-256 | Finalization artifact / ZIP SHA-256 | Report JSON SHA-256 |
|---|---:|---|---|---|
| cohort100e / #19580 | 52716920267 | #18226536654 / `aa6ebad50208ef03664c27683e6f5a172718cf1c2a9171b95bbafab1cd5defbc` | #18226511848 / `bb907fda857febe5d6a4cc164ceba2ee705f9635dd8641c9e6ab14a1a722f720` | `eb9f08d100abf50ac4fadb315daa7b7efb6ded4e4cad66c0fade50f6533fa4be` |
| cohort100f / #19581 | 52716926326 | #18226062741 / `2d05555c83a573b499009700e291dcc2e06b83dda602b424c1d3c9045467bc03` | #18226806247 / `cbf0ce6c180b285e21c4f1e8660cf959523b17f5b3aa691f361bb917200d4953` | `c751bfb1650410747a8543d0e7e773b3cbc251b304476809f4f8cb27400eea8e` |
| cohort100g / #19582 | 52716934361 | #18226364113 / `eef13f5e78e4a874bc211a421a3faf897fa1b2b48720983c5b5ed0fe0dafe8d4` | #18226985685 / `0234d05fbd74e322ee16d931b9accd84fa9d09a20bd158f26d6e0ac2ae085007` | `f6f6350fe4c6d3681ecb00d4f152c33a5df4ece2aa53fe53bdba218453444c70` |
| cohort100h / #19583 | 52717065292 | #18226716398 / `ff16b4c4559a776f23f7b504feb3ad877f4a3c93656b6ab2ea1426c24dfdc43a` | #18225409236 / `e12e6de486dab3e6198964a57d479471eaf165d6e33ccc9ed2cf65af6dc8b273` | `19cf5ca95f888e926391d9bd79bbaae4d5e6e1fc161f1ca91fb79d701d786c77` |

| Measure | Observed value |
|---|---:|
| Earliest admission | 2026-12-30 08:53:36Z |
| Last terminal-state read-back | 2026-12-30 09:02:53.999Z |
| Aggregate elapsed / rate | 557,999 ms / 10.75 requests/minute |
| Admission runner wait | 395 s |
| First three Apply run creations | 09:01:03Z–09:01:08Z |
| Fourth Apply run creation | 09:01:56Z |

The first queue drain selected three envelopes; the fourth was dispatched later by a separate issue-event run. This cohort exposed the label-filtered queue-inventory gap fixed by PR #19594. It did not qualify the 100/minute threshold.

## Evidence addendum — 2026-12-30: post-PR #19594 cohort (100i–100l)

After PR #19594 merged, a fresh four-envelope cohort (#19596–#19599) reused the same 100 disjoint public targets with new batch IDs, request IDs, and idempotency keys. One admission run (#52723618436) recovered all four durable states, including #19599, which was created after the first issue event began. That same queue drain authorized all four dispatches within six seconds (09:43:34Z–09:43:40Z); the four Apply runs were created 09:43:36Z–09:43:41Z. This verifies that the corrected inventory discovers all four admitted envelopes in one serialized drain.

| Batch / Issue | Apply run | Shard artifact / ZIP SHA-256 | Finalization artifact / ZIP SHA-256 | Report JSON SHA-256 |
|---|---:|---|---|---|
| cohort100i / #19596 | 52723737848 | #18228444209 / `6490b6f21566072aa148ff4c6c4b27974e0ae5ef52a6df9eadb1109bed45bb2e` | #18229637831 / `b018e51ea096d47a5740bf9d5e65d71603f89d7bc0df5e4b47cd26cee27bb40a` | `425f3aa2191b461b3bed7c16a09b35d95fafc7bc7714a55032fa70f61182d4ba` |
| cohort100j / #19597 | 52723742841 | #18229192704 / `3c47399bb599a1932c7f6a65669a3c3557867807a654322ac65e4aa52088cb10` | #18228444255 / `0ec326eaaeb87fc07a91ab279e63f5ff6a6eb8a6bcdeea04a2bb06bb0500356b` | `ca35f5f89b48d2aaef617f7559cbcf94f13f56757bbb494da2bfc591d0cf28a5` |
| cohort100k / #19598 | 52723747832 | #18229830625 / `4ff11c8b3849a454f6e25264df9976c909a383fd85a4f0de4f2da27f7d6975ed` | #18229013133 / `7d0f2cf5cdef2133cf89509812f9ed37d00c69b17d541226447a69ff3a86de94` | `7242cff6c88477c96c70d46d3a3cb0708d654d1db1d8ebe61a1dd8bab8b8672d` |
| cohort100l / #19599 | 52723752878 | #18228813716 / `4f23b4d0fd452754127f6feca235bb21ede53a4c600f74bb987aa7c9cec8c5f6` | #18230175975 / `9e97232f15cb75139dcfcf4842d7bccbe99d838ef1ed5c264134bc8faa127775` | `b9dfdd05f5be7c9e44dc37e5e9eb9138e376da615743c978a760183319406ae5` |

Integrity: **100/100 succeeded**, 0 failed, 0 unresolved; 100 distinct repositories, 100 distinct request IDs, 100/100 API-usage snapshots present, and no secondary-rate-limit signal. All four shard archives contained 25 result files; all four finalization reports and terminal-state digests were read back.

| Measure | Observed value |
|---|---:|
| Earliest durable admission | 2026-12-30 09:42:47Z |
| Last terminal-state read-back | 2026-12-30 09:45:37.670Z |
| Aggregate elapsed / rate | 170,670 ms / 35.16 requests/minute |
| Four dispatch authorizations | 09:43:34Z–09:43:40Z, one admission run |
| Apply correlation jobs | 09:44:01Z–09:44:26Z |
| Target shard jobs | 09:44:42Z–09:45:24Z |
| Finalization jobs | 09:45:11Z–09:45:45Z |
| Capacity qualification | **False** — below 100/minute |

The queue-discovery fix improved aggregate admission-to-terminal throughput from 10.75 to 35.16 requests/minute (3.27×) and eliminated the delayed fourth dispatch. The target-shard execution window itself was 42 seconds, but runner allocation, staged workflow handoffs, and finalization increased end-to-end elapsed to 170.670 seconds. All four individual finalization reports also have `capacity_qualified=false`. Do not claim 100 requests/minute or enable production admission from these results; the end-to-end 60-second threshold remains unmet.

### Finalization manifest/result digests

| Batch | Manifest digest | Final result digest |
|---|---|---|
| cohort100e | `sha256:7fdefc15fcad7918d19e38b0b2c3784e0dbe92d6c6a8dbe55fba505534b77fa5` | `sha256:86088dc3c3a856b74344b5286c5ca12768240a31b207ebb497a571e0b72a631d` |
| cohort100f | `sha256:297ca54bc0f57ec1c2b3aced2db2d1ff4019ff47600812b401fb2b9ce8e8ea55` | `sha256:e2bb1d82bf3780990b7eeb07b747e8b2f0b697a8de472ce52152f8346158f6f5` |
| cohort100g | `sha256:8c63c6cd5e0c9c06a083afc8a9e4c749b0d518fd68076785ad05335447e9163c` | `sha256:02c9a49b30e21ac571cf24a107b01b3af323b7bead8ee979701c8e3f06cbe461` |
| cohort100h | `sha256:1ad069e6f8943d77bea6a7cd87aa5fb0a0061396e9ee8eaee1133803fb553aa3` | `sha256:f9334fc8e0cd419bc6c8f2526f7bbc3b367e7ea9a826dc12e2ec7144b6f1f42a` |
| cohort100i | `sha256:228faa33de5e9df52b5821e664de0c4a5f6f7f744ffdbe3e94c97bd486d4069d` | `sha256:7169b76d733f4811d5f75adba8903c5f7746084ef05578606888b48bc416e994` |
| cohort100j | `sha256:7647c332c75f3395e42109b940664b57961a51968c46021c9ea18d1ce3f7a268` | `sha256:8d8855869da8df8bec4723cbe01956cca05b3c685fc1fbd2608c116b20e50ee8` |
| cohort100k | `sha256:3570f2a381f14c1059325efdda3fe0feb95e8368c55c06e22aa4ba55bab77b9d` | `sha256:21b148e4df8b85136a3db2cfe979449a18a5ec7eaaf9c93d9491845ac8ecc4c0` |
| cohort100l | `sha256:9bb4626c72f5aa03218c6d0c174cad2a79ba5f4213515dabcfe7e6b05c579c63` | `sha256:11e16b4342b2e12a1a9ba7a68f3658b7551481fb348e894c1120dc653b624df2` |


## 2027-01-01 fresh Gateway queue-discovery cohort

Five consecutive live Gateway Issue Inbox Apply-queue runs completed successfully during the 2027-01-01 operating window. Each run executed the same serialized `discover` job in `.github/workflows/gateway-inbox-queue.yml`; all five used distinct GitHub-hosted runner IDs and reached terminal success. Job runner wait is measured from the job's `created_at` (queued) timestamp to `started_at`; execution duration is `completed_at - started_at`.

| Queue workflow run | Job queued (UTC) | Job started (UTC) | Job completed (UTC) | Runner wait | Job duration | Runner ID | Result |
|---|---|---|---|---:|---:|---:|---|
| [#53176741762](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/53176741762) | 17:56:52 | 17:56:55 | 17:57:08 | 3 s | 13 s | 1000519229 | success |
| [#53176767881](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/53176767881) | 17:57:09 | 17:57:11 | 17:57:24 | 2 s | 13 s | 1000519232 | success |
| [#53176812385](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/53176812385) | 17:57:29 | 17:57:31 | 17:57:44 | 2 s | 13 s | 1000519237 | success |
| [#53176836792](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/53176836792) | 17:57:45 | 17:57:47 | 17:57:57 | 2 s | 10 s | 1000519240 | success |
| [#53176871785](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/53176871785) | 17:58:01 | 17:58:15 | 17:58:38 | 14 s | 23 s | 1000519243 | success |

| Measure | n | p50 | p95 | Range |
|---|---:|---:|---:|---:|
| Queue-discover runner wait | 5 | 2 s | 14 s | 2–14 s |
| Queue-discover job duration | 5 | 13 s | 23 s | 10–23 s |

This is a fresh, comparable sample for the Gateway queue-discovery job only. It is not an App-installation API quota sample, Apply target-execution sample, target-CI sample, or end-to-end logical-request throughput cohort. The five successful jobs show that runner admission was low during this short window; they do not invalidate the earlier 252-second and 279-second runner-wait outliers or establish sustained runner availability. Keep the samples as a separate time-window population and retain the prior outliers. No production admission, queue, concurrency, or retry defaults are changed by this observation.
