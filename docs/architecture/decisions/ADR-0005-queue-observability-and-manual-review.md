# ADR-0005: Measure queue scan cost and preserve operator review visibility

- Status: Accepted
- Date: 2026-12-11
- Related: [ADR-0002](ADR-0002-request-lifecycle-reconciliation.md), [ADR-0003](ADR-0003-bounded-sequential-queue-batches.md), [Issue #2510](https://github.com/mojtaba-arvin/github-agent-gateway/issues/2510)

## Context

The queue is durable and sequential, but repeated scans and per-Issue comment reads can consume API capacity. Optimizing without a baseline risks weakening request validation or terminal-result reconciliation. Manual-review records also need a stable operator discovery path after they are removed from the admission queue.

## Decisions

### 1. Measure before optimizing

Every queue drain records sanitized counters for:
- total scan elapsed milliseconds;
- Issues scanned and request count selected;
- API calls split into reads and writes;
- Issue collection pages and Issue-comment pages;
- exact Gateway Actions run lookups;
- API errors and rate-limit responses;
- oldest selected request wait time;
- manual-review records surfaced.

Do not log request bodies, raw comments, credentials, or target payloads. Metrics are control-plane operational evidence, not an authorization cache.

### 2. Keep manual review separate from admission

- gateway-request remains the admission/discovery label.
- manual_review records are indexed under gateway-manual-review.
- Persist the queue marker and add the manual-review label before removing gateway-request.
- The scanner reads both indexes and deduplicates by Issue number.
- The operator report lists Issue number/link, request ID, and a bounded sanitized reason.
- Manual-review records are never selected for Apply. They remain visible until independently reconciled to completed or failed, at which point both labels may be removed.

### 3. Preserve exact live reads at safety boundaries

No stale cache may authorize Apply, confirm an actor, validate the request digest, correlate a queue run, or reconcile a terminal result. Any future cache is advisory only and must be revalidated against live GitHub state before a state transition.

### 4. Optimize only from measured evidence

After collecting representative runs:
- identify the dominant read/write/page cost;
- reduce redundant reads only when exact request and run identity checks remain live;
- retain bounded pagination and fail-closed behavior;
- add load and recovery tests before changing scan cadence, batch size, or retry semantics.

No API reduction is accepted if it makes an ambiguous request eligible for replay or hides manual-review work.

## Acceptance

- Unit tests cover metric counters and manual-review report/index behavior.
- CI reports exact queue metrics without sensitive request content.
- A live queue run demonstrates metrics and a persistent manual-review index.
- A later optimization proposal cites measured baseline data and retains all ADR-0002 safeguards.
