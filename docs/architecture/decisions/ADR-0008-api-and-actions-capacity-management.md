# ADR-0008: Manage GitHub API and Actions execution capacity as separate shared resources

- Status: Accepted
- Date: 2026-12-19
- Owners: Gateway maintainers
- Related: [ADR-0001](ADR-0001-gateway-control-plane-quota-isolation.md), [ADR-0002](ADR-0002-request-lifecycle-reconciliation.md), [ADR-0003](ADR-0003-bounded-sequential-queue-batches.md), [ADR-0005](ADR-0005-queue-observability-and-manual-review.md), [ADR-0006](ADR-0006-asynchronous-apply-dispatch.md), [ADR-0007](ADR-0007-app-api-capacity-efficiency.md)
- Tracking: [#9897 decision record](https://github.com/mojtaba-arvin/github-agent-gateway/issues/9897), [#9898 baselines](https://github.com/mojtaba-arvin/github-agent-gateway/issues/9898), [#9899 API admission controller](https://github.com/mojtaba-arvin/github-agent-gateway/issues/9899), [#9900 Actions runner capacity](https://github.com/mojtaba-arvin/github-agent-gateway/issues/9900)

## Context

Gateway experiences two related but distinct capacity constraints:

1. **GitHub API installation capacity.** Target operations, Bootstrap, instance/source discovery, and other installation-token clients consume the applicable rate-limit buckets of the same GitHub App installation. Minting more short-lived tokens from that installation does not create independent quota. REST core, GraphQL points, Search, secondary limits, and upload limits are distinct resources and must not be collapsed into one counter.
2. **GitHub Actions execution capacity.** Workflow runs may wait for a runner, queue workers may overlap or incur avoidable runner hops, and polling/continuation can add delay. Runner wait is not API latency, target execution duration, or proof of API quota exhaustion.

ADR-0001 already isolates Gateway-local Issue/Comment bookkeeping onto the Gateway repository's job-scoped `GITHUB_TOKEN` and reserves App installation tokens for target-scoped privileged operations. ADR-0007 requires complete App-token measurement before optimization. ADR-0003, ADR-0005, and ADR-0006 define the durable queue, bounded target-isolated admission, queue observability, and asynchronous dispatch behavior. This ADR composes those decisions into one operational capacity architecture; it does not supersede their safety contracts.

Current telemetry in `gateway/api_usage.py` and the App API sample report is useful but not yet a statistically controlled capacity baseline. Cumulative `X-RateLimit-Remaining` snapshots cannot be attributed as per-operation quota deltas. Existing queue scan counters use the workflow token and must never be reported as App installation consumption.

## Decision

### 1. Keep one App identity and the existing credential boundary

- Keep the existing operator-owned GitHub App and short-lived, exact-repository, least-privilege installation tokens.
- Do not add Apps, PATs, user tokens, or token-mint volume as a quota multiplication strategy.
- Gateway-local Issue Inbox, durable queue bookkeeping, and result publication continue to use the job-scoped Gateway `GITHUB_TOKEN` under ADR-0001.
- Target repository operations continue to use exact target-scoped App installation tokens.
- Any bounded Gateway-source or Actions inventory read using an App token remains attributed to the same installation budget.
- Never broaden permissions to address rate limits. Permission failures remain authorization failures, not capacity signals.

### 2. Maintain two independent capacity ledgers

**API capacity ledger** records actual HTTP attempts made by Gateway-owned installation-token clients and logical operations:
- credential class (installation token or App JWT; never token value or token fingerprint);
- API family and resource class (REST core, GraphQL points, Search, secondary limit, upload, or unknown);
- HTTP method and normalized endpoint family;
- status class, request-attempt count, elapsed time, and bounded response-size class where useful;
- allowlisted rate-limit limit/remaining/reset/resource and Retry-After observations.

**Actions capacity ledger** records:
- workflow and job queued/started/completed timestamps;
- runner wait separately from job execution duration;
- workflow/job queue age, continuation dispatch delay, and oldest durable request age;
- queued/in-progress/pending/requested inventory and exact worker identity;
- selected, deferred, due-but-not-selected, failed, and manual-review counts.

The ledgers must not infer one resource from the other. A run waiting for a runner does not consume API quota until its code makes API calls; an API 403 is not automatically a runner-capacity event.

### 3. Preserve telemetry privacy and fail-open measurement semantics

- Use low-cardinality normalized route families only. Never record tokens, Authorization, raw URLs, owner/repository names, refs, query strings, request payloads, response bodies, or arbitrary user-controlled fragments.
- Retain only explicitly allowlisted rate-limit headers and bounded numeric/timestamp values.
- Aggregate nested clients exactly once per logical operation; record each HTTP attempt once, including failures.
- Telemetry is best-effort. A telemetry exception must never alter authorization, mutation, retry, or terminal outcome.
- Metrics are diagnostic and never authorization evidence or a substitute for live identity/digest/permission/read-back checks.

### 4. Measure before assigning numeric budgets

- Establish repeatable workloads for read-heavy, write-heavy, Bootstrap, instance qualification, and mixed independent-target operations.
- Capture at least five comparable observations for each selected workload and report sample size plus p50/p95.
- Report cumulative rate-limit snapshots as snapshots only. Do not subtract snapshots across unrelated windows or attribute them to one operation.
- Measure runner queued-to-started time from exact GitHub timestamps; do not infer it from workflow wall-clock duration.
- Do not set production concurrency limits, per-resource thresholds, or a reserve percentage until the controlled baseline supports them.
- Never deliberately exhaust the production installation quota. Use deterministic fixtures and bounded live acceptance instead.

### 5. Add installation-aware admission shaping after the baseline

The controller is a policy layer over the existing durable Issue queue, not a new queue or external service.

- Bound global in-flight App installation work using measured per-resource demand and observed provider headroom.
- Preserve at most one active mutation per target repository and existing bounded cross-target concurrency.
- Use explicit priority classes: (a) security, recovery, and reconciliation required to preserve truthful durable state; (b) admitted Apply/Release work; (c) background discovery and optional read-only work.
- Reserve a measured headroom margin for class (a); do not invent a numeric reserve before baseline evidence.
- Apply fairness/aging so low-priority work cannot starve indefinitely.
- Defer work durably in GitHub Issues with a due time and sanitized reason. The queue marker remains authoritative; labels and Actions dispatches remain indexes/wake-up hints only.
- Never use a global Actions concurrency group as the durable queue: GitHub may replace a pending run in a concurrency group.
- Keep API resource classes independent. Exhaustion of GraphQL points must not be interpreted as REST core exhaustion.

### 6. Keep rate-limit deferral distinct from other failures

- Retry/defer only an explicit primary or secondary provider rate-limit rejection with evidence that the operation was rejected before mutation acceptance.
- Calculate due time from Retry-After when valid, otherwise from a valid reset timestamp under the existing bounded policy.
- Permission-denied 403, malformed authorization, 404 ambiguity, transport failure, ambiguous 5xx, accepted mutation with failed read-back, and unknown mutation outcome are not automatically replayable.
- Reconcile exact mutation evidence and target state before any new attempt when acceptance is ambiguous.
- A rate-limit response during a read-only preflight can defer admission; it cannot authorize a write.

### 7. Optimize only measured hotspots

After the baseline, select the smallest high-value optimization:
- bounded batching/GraphQL only when measured cost is lower and exact history/identity semantics remain equivalent;
- conditional requests and advisory caching only for stable reads;
- shared query planning only when repeated read demand is demonstrated;
- pagination changes only with complete fallback for older history and malformed/partial responses.

Every optimization must preserve actor identity, exact target identity, permission checks, request/body digest, idempotency, live Apply-boundary duplicate validation, workflow correlation, read-back, reconciliation, and privacy. A cache may reduce redundant reads but must never authorize Apply or prove terminal state.

### 8. Improve Actions capacity independently

- Keep the durable FIFO and bounded batches from ADR-0003; preserve one request per target per batch and per-target serialization.
- Keep asynchronous dispatch and short queue-drain critical sections from ADR-0006.
- Measure runner wait, queue age, continuation delay, and execution time independently.
- Prevent duplicate/overlapping queue workers using exact workflow identity, durable leases, and read-back; do not create overlapping Apply workers to compensate for a queued runner.
- Reduce unnecessary runner hops and polling only where live evidence supports the change.
- Isolate per-request failures so one bad request does not terminate unrelated work in a bounded batch.
- Keep the scheduled scanner/reconciler as recovery for coalesced or cancelled wake-ups.
- Do not introduce Codespaces, a personal-workstation runner, a new execution runtime, paid overage, or an external service as part of this capacity decision. GitHub Actions remains the canonical CI and exact-SHA check system.

## Rollout and dependency order

1. **Decision record:** publish this ADR and link the implementation work.
2. **Measurement audit and baseline:** verify coverage of every installation-token HTTP client, nested Bootstrap/source discovery paths, and queue/Actions timestamps; close any gaps; collect controlled comparable workloads. Existing Issue #3044 is historical completed work and must not be duplicated.
3. **API admission controller:** only after measured resource demand exists, add bounded installation-aware admission, priority reservations, fairness, and durable deferral.
4. **Actions queue optimization:** independently use runner wait evidence to remove duplicate workers, unnecessary polling/hops, and avoidable head-of-line delay without changing durable admission.
5. **Optimization loop:** benchmark each batching/cache/query-plan change against the same workload matrix and retain only measured improvements.

## Acceptance and success measures

- No new App, PAT, widened permission, consumer secret, external runtime, or token-multiplication mechanism.
- Every Gateway-owned installation-token HTTP attempt is attributed once to a sanitized logical operation and resource class, or explicitly listed as an uninstrumented boundary with an owner and remediation.
- API and Actions metrics are reported separately with p50/p95 and sample sizes.
- Admission never drops accepted work, violates per-target serialization, or replaces durable queue state with an ephemeral concurrency primitive.
- Under bounded saturation, recovery/reconciliation remains serviceable, normal work remains fair, and no unsafe mutation is replayed.
- Any claimed improvement is demonstrated on at least five comparable workload runs and does not regress security, correctness, latency bounds, or queue durability.
- No live production quota exhaustion test is performed.

## Consequences

- Gateway has one coherent operational model for capacity while retaining separate measurements and controls for API quota and Actions runner supply.
- Numeric limits are evidence-derived rather than guessed.
- The durable GitHub Issue queue remains the only admission source of truth.
- API optimization and runner optimization can proceed independently without conflating their metrics or failure modes.
