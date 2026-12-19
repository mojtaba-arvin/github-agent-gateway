# ADR-0007: Reduce GitHub App API demand without weakening authorization

- Status: Accepted
- Date: 2026-12-12
- Amended: 2026-12-19 (bounded Gateway Actions inventory read token)
- Owners: Gateway maintainers
- Related: [ADR-0001](ADR-0001-gateway-control-plane-quota-isolation.md), [ADR-0002](ADR-0002-request-lifecycle-reconciliation.md), [ADR-0003](ADR-0003-bounded-sequential-queue-batches.md), [ADR-0005](ADR-0005-queue-observability-and-manual-review.md), [Issue #3044](https://github.com/mojtaba-arvin/github-agent-gateway/issues/3044)

## Context

A Gateway Release operation received GitHub's explicit `GitHub API rate limit exceeded for installation` response. The installation token is correctly authenticated as a GitHub App installation token; creating more tokens from the same installation does not create independent quota.

ADR-0001 already isolates Gateway-local Issue Inbox bookkeeping onto the Gateway repository's `GITHUB_TOKEN`, while target repository operations use least-privilege GitHub App installation tokens. That boundary is correct and remains in force. The remaining capacity problem is the aggregate volume and concurrency of App-installation API requests across target operations and Gateway-owned App-token reads.

Existing queue telemetry measures Gateway-local Issue/Actions bookkeeping. On 2026-12-19, queue run #50466411222 received repeated HTTP 403 rate-limit responses while reading bounded Gateway Actions workflow-run inventory; it failed closed and selected zero requests. The failure was isolated to read-only Actions inventory, not Issue/Comment writes or an Apply mutation. The queue needs a narrow read credential for that exact API family, with rate-limit headers retained as sanitized diagnostics. The shared target REST executor preserves rate-limit headers on failures, but successful requests are not aggregated into a logical operation profile. Bootstrap and instance qualification also use separate HTTP clients, so measuring only the primary executor would produce an incomplete picture.

## Decision

### 1. Preserve one central GitHub App identity

- Keep the existing operator-owned GitHub App as the central identity.
- Continue minting short-lived installation tokens scoped to the exact repository and minimum registered operation permissions.
- Do not introduce PATs, user tokens, extra Apps, or additional tokens as a quota multiplication strategy. Tokens from one installation share that installation's applicable rate-limit budget.
- Never broaden permissions to compensate for a rate-limit response.

### 2. Preserve the control-plane / target-plane credential boundary

- Gateway-local Issue/Comment bookkeeping and durable queue-record writes continue to use the Gateway repository's job-scoped `GITHUB_TOKEN` under ADR-0001.
- The preview workflow's queue wake-up and stale queue-worker cancellation use the Gateway repository's job-scoped `GITHUB_TOKEN` with Issues:read, Pull Requests:read, and Actions:write. This token remains repository-local and is not forwarded to target repositories. The preview workflow does not mint a Gateway App token.
- Bounded read-only GETs for the Gateway repository's Actions workflow/run inventory use one repository-scoped Gateway App token per queue job with only Metadata:read and Actions:read. This is a narrow exception for the observed 403 inventory failure, not a quota-multiplication strategy: the calls count against the same Gateway App installation budget and must remain measured. The App token is never used for Issue/Comment writes, explicit dispatch, cancellation, target repositories, or any mutation.
- The read token is used only for GET requests under the exact Gateway repository `/actions/*` API path, including the repository-ID API alias when GitHub pagination returns it. It is never used for Issue/Comment operations, workflow dispatch, cancellation, target repositories, or any mutation.
- Target repository operations continue to use exact target-scoped GitHub App installation tokens.
- Gateway-source reads performed by protected workflows may use a separately scoped App installation token; those requests still count against the same App installation budget and must be measured.
- Installation-wide metadata discovery remains isolated to its explicitly registered GH-023 operation.
- No Gateway-local token is forwarded to a target; no target token is exposed to Issues, artifacts, logs, or consumer repositories.

### 3. Measure the complete App-token request path before optimizing it

Every HTTP attempt made with an App installation token by the shared executor, Bootstrap adapter, and instance/source discovery clients must contribute to one logical operation usage profile. Record:
- API family (REST, GraphQL, or upload);
- HTTP method and a normalized endpoint family, never the raw path;
- credential class (installation token versus App JWT);
- status class, elapsed milliseconds, and request-attempt count;
- allowlisted rate-limit resource, limit, remaining, reset, and Retry-After values when supplied.

Metrics are aggregate diagnostics, not authorization evidence. They must never contain tokens, headers other than the allowlist, response bodies, request payloads, repository names, refs, arbitrary URLs, or user-controlled path/query fragments. A telemetry failure must not change the execution result.

### 4. Optimize by measured cost, not by API fashion

After the first complete baseline:
- Prefer one bounded GraphQL query when it genuinely replaces multiple REST reads at lower resource cost.
- Prefer REST conditional requests and bounded cache reuse for data that is demonstrably stable.
- Introduce a shared query/data planner only for repeated reads proven by the measurements.
- Treat REST core, GraphQL points, Search, and secondary rate limits as distinct resource classes.
- Do not assume that one GraphQL request is free or cheaper; record its resource cost and remaining budget.
- Any cache is advisory. It must not authorize an Apply, establish actor or repository identity, validate request/body digests, prove App installation membership, correlate a workflow run, or replace a required live precondition/read-back.
- Keep GraphQL documents and endpoint families allowlisted and bounded; no unrestricted query execution.

### 5. Keep GitHub-native execution, but do not distribute privilege

- The Gateway remains the Control Plane and sole authority for privileged cross-repository operations.
- GitHub Actions in a consumer repository may execute only repository-local inspect/test/build or other explicitly approved local work with that repository's own least-privilege `GITHUB_TOKEN`.
- Do not move privileged target operations into consumer workflows or require external maintainers to install workflows, secrets, or credentials.
- GitHub Actions events are repository-local triggers and wake-up signals; they are not a cross-repository Webhook receiver. No public Webhook endpoint or external server is introduced.
- Artifacts carry bounded evidence outputs; they are not a command queue or authorization channel. The durable Gateway Issue queue and its exact lifecycle markers remain authoritative.

### 6. Preserve throughput and safety together

- Keep the existing durable admission queue, per-target serialization, bounded cross-target concurrency, idempotency, and reconciliation contracts from ADR-0002/0003.
- Do not replace the durable queue with a global Actions concurrency group; pending-run replacement can lose accepted work.
- Capacity controls may shape bursts and reserve capacity for Apply/Release, but waiting/retrying is resilience behavior, not a throughput optimization.
- Never automatically replay a write after an ambiguous transport, partial result, or post-write failure.

### 7. Make optimization evidence-driven

A subsequent optimization is accepted only when a repeatable benchmark shows:
- fewer App-installation API calls or lower resource-point consumption per successful logical operation;
- no regression in exact target identity, permission, privacy, idempotency, read-back, or reconciliation checks;
- bounded latency and failure behavior under representative concurrent operations.

Live tests must not intentionally exhaust the production installation quota. Software completion does not depend on observing a real quota-exhaustion event.

## Consequences

- Gateway keeps one central App identity and a strict least-privilege trust boundary.
- Operators can identify which logical operations and API families consume installation capacity, including nested Bootstrap and source-read calls.
- GraphQL batching, cache, query planning, and workload placement become evidence-based follow-ups rather than speculative rewrites.
- No external infrastructure, Webhook receiver, PAT, or consumer secret is required.
- Queue Issue/Comment writes, explicit dispatch, and stale-run cancellation remain on the job-scoped `GITHUB_TOKEN`; bounded Gateway Actions inventory reads use the repository-scoped App token and are measured against the same Gateway App installation budget. Target App API telemetry remains separately attributed, and no token is treated as an independent quota multiplier.
