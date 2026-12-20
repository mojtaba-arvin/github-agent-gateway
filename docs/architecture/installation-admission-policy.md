# Installation-aware admission policy

## Status

The deterministic policy core is implemented in `gateway/admission.py`. It is deliberately a pure decision engine and is not yet connected to production dispatch. No new concurrency, rate-limit, or reserve defaults are enabled by this change.

The accepted capacity-management decision in ADR-0008 remains authoritative: durable Issues remain the source of truth; target mutations remain serialized; rate-limit deferral must not drop or replay accepted work; and numeric budgets must come from measured evidence.

## Resource buckets

The policy keeps independent provider capacity domains separate:

| Bucket | Signal | Treatment |
| --- | --- | --- |
| `rest_core` | REST `core` rate-limit resource | Core request budget |
| `graphql_points` | GraphQL rate-limit resource | Point budget, not REST request count |
| `search` | Search rate-limit resource | Search-specific budget |
| `secondary` | Explicit secondary-limit classification | Separate cooldown using `Retry-After` / reset evidence |
| `upload` | Upload API family or upload resource | Upload-specific budget |
| `unknown` | Missing or unrecognized resource evidence | Fail closed; do not silently assume REST core |

A request is classified from observed API-family and rate-limit-resource signals. A caller-supplied priority is not accepted as authoritative.

## Priority and fairness

Priority is derived from the reviewed API operation registry and explicit recovery allowlist:

1. **Recovery** — workflow cancellation and Gateway reconciliation operations.
2. **Apply/release** — operations whose registered permission set includes a write permission, plus explicitly enumerated internal mutations.
3. **Background** — reads, inventory, and unrecognized operations by default.

For GraphQL, the caller must pass the mutation classification produced by the trusted query parser. For dual-mode Bootstrap operations, Apply classification must come from the validated Apply/idempotency contract. The request body cannot set its own priority.

Within a priority class, older admitted work is selected first. Aging promotes a request one priority level per configured aging interval, with a floor at Recovery. The interval is a required policy value; this module does not invent a default.

## Reservations and bounds

The policy requires explicit configuration for:

- maximum installation-wide in-flight operations;
- minimum global slots reserved for actionable recovery work;
- per-resource headroom reserved for recovery;
- resource snapshot maximum age; and
- fairness aging interval.

The caller must also provide an estimated resource cost for each request and the active in-flight cost by resource. Missing, stale, or unknown resource snapshots defer work instead of assuming capacity. Exhaustion in one bucket does not freeze unrelated buckets. The existing one-mutation-per-target invariant remains independent of the global limit.

All numeric policy values are constructor-required. They must be derived from the baseline and per-operation p50/p95 API usage; they must not be copied from examples or guessed.

## Observe-only telemetry schema

The API usage artifact schema v4 records the resource class and operation variant alongside each safe route-family aggregate. Variants isolate GraphQL queries from mutations and Bootstrap submodes. Groups include `observed_cost_units` and `cost_units_known_count`: REST core, Search, and Upload attempts count as one observed request unit; GraphQL contributes provider-reported point cost only when the response exposes it. Unknown or missing GraphQL point costs are not fabricated.

Installation rate-limit snapshots include `observed_at_epoch`, `remaining_units`, `reset_at_epoch`, and, when present, absolute `retry_after_epoch`. Only artifacts marked `credential_kind=installation` are eligible for installation-capacity calculations; user and job-token usage remains separately identified.

A detected secondary/abuse limit is recorded as a separate `secondary` cooldown event. Its retry-after time is represented as a global cooldown overlay, not as REST-core remaining headroom. The admission state carries `secondary_cooldown_until_epoch`, which defers all API resource buckets until the cooldown expires.

Artifacts remain sanitized aggregates: no token, raw URL, request/response body, owner/repository identifier, or branch/ref value is stored. The schema provides observations only; it does not change dispatch or infer numeric budgets.

## Bounded aggregation and shadow evaluation

`gateway.admission_observations` aggregates at most 100 sanitized schema-v4 usage artifacts. It uses only `credential_kind=installation` for capacity and cost evidence, filters rate-limit snapshots by their own observation time, and filters operation-cost samples by the artifact's `generated_at_epoch`. The snapshot age and cost-sample window are explicit inputs, not guessed constants.

Per-operation-variant/resource-class cost samples are aggregated per logical operation run. Variants separate GraphQL queries from mutations and distinguish Bootstrap Preview, Apply, audit, and record modes. A single request may consume more than one resource bucket, so the policy carries a cost map and validates every bucket before admission. Nearest-rank p50/p95 values are published only after at least five valid samples for each observed bucket; if any observed bucket is insufficient, that operation variant is not eligible for shadow evaluation. The aggregator selects the latest fresh snapshot for each resource class and the latest secondary-limit event for the global cooldown.

The optional shadow evaluator requires both an explicit policy object and a candidate snapshot. It requires opaque SHA-256 target identifiers, explicit mutation classification, trusted GraphQL mutation classification, and validated Bootstrap Apply state. It checks all resource buckets for each operation and identifies the exact blocked bucket. Requests without sufficient cost samples for every observed bucket are marked `not_evaluated`. Shadow decisions are reports only; they never alter queue markers, dispatch, retry timing, or target state.

The queue worker writes a bounded candidate snapshot containing current dispatching work and validated due requests in the current batch window, including requests withheld by per-target serialization. Request IDs and target repository identities are SHA-256 hashed; no Issue number, raw repository, branch, or ref is exported. The queue workflow uploads this snapshot as a short-lived artifact after dispatch selection.

The CLI `scripts/aggregate_gateway_api_usage.py` consumes downloaded `gateway-api-usage.json` artifacts and writes a bounded JSON report plus an optional Markdown summary. It performs no network calls. The manual-only workflow `gateway-admission-observer.yml` downloads at most 100 bounded artifacts, selects the latest candidate snapshot, and runs the aggregator with operator-supplied snapshot and cost-sample freshness windows. Its required `gateway_request_id` input is injected by the protected GH-001 dispatcher (it must not be supplied in the caller's `inputs` object), and `run-name` includes that exact value so the dispatcher can correlate the workflow run without guessing. If the repository variable `GATEWAY_ADMISSION_POLICY_JSON` contains a reviewed policy object, the workflow also emits shadow decisions using the latest fresh candidate snapshot. Without that variable it publishes telemetry only. Shadow output never changes queue markers, dispatch, retry timing, or target state.

## Decision outcomes

The pure selector returns an explicit decision for every request, including:

- `admitted_within_measured_budget`;
- `global_in_flight_capacity`;
- `reserved_recovery_capacity`;
- `reserved_resource_headroom`;
- `resource_rate_limited`;
- `resource_capacity`;
- `resource_snapshot_stale` / `resource_snapshot_unavailable`;
- `target_mutation_already_in_flight`; and
- `not_due`.

Deferrals carry a retry time when a trusted reset, retry-after, or durable due time is available. The selector performs no network calls and does not mutate queue state; production integration must persist deferrals and leases through the existing durable Issue queue and revalidate before Apply.

## Rollout boundary

The next integration stage must:

1. collect installation-scoped resource snapshots and per-operation cost distributions;
2. publish shadow admission decisions without changing dispatch;
3. compare predicted decisions against actual API usage and terminal queue outcomes;
4. configure explicit limits and reserves from those measurements;
5. enable bucket-specific deferral while preserving durable admission and target serialization; and
6. verify bounded concurrency, recovery reservation, fairness under aging, and no lost/replayed requests in controlled live runs.

Until these conditions pass, production continues using the existing durable queue and rate-limit deferral behavior. The policy core alone does not close the capacity-controller issue.
