# GitHub App API usage samples — 2026-12-12

This record summarizes the sanitized `gateway-api-usage` workflow artifacts produced by live Apply operations. It measures API calls made by the target-operation GitHub App installation client, not the queue scanner's `GITHUB_TOKEN` traffic.

## Sample inventory

| Source Issue | Apply run | Operation / capability | App API requests | Elapsed | Method/status breakdown | Core rate-limit snapshot |
|---|---:|---|---:|---:|---|---|
| [#3554](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48959988393) | 48959988393 | `rest.repository.metadata.get` / GH-012 | 1 | 319 ms | 1 GET 2xx | limit 5550; used 500; remaining 5050 |
| [#3559](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48961333554) | 48961333554 | `rest.refs.delete` / GH-005 | 15 | 5935 ms | 15 GET 2xx | used 37; remaining 5513 |
| [#3561](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48961427877) | 48961427877 | `rest.refs.delete` / GH-005 | 15 | 7087 ms | 15 GET 2xx | used 43; remaining 5507 |
| [#3563](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48961653916) | 48961653916 | `rest.refs.delete` / GH-005 | 20 | 6243 ms | 18 GET 2xx, 1 GET 4xx, 1 DELETE 2xx | used 49; remaining 5501 |
| [#3564](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48961797878) | 48961797878 | `rest.refs.delete` / GH-005 | 20 | 7440 ms | 18 GET 2xx, 1 GET 4xx, 1 DELETE 2xx | used 53; remaining 5497 |
| [#3565](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48961947705) | 48961947705 | `rest.refs.delete` / GH-005 | 20 | 9589 ms | 18 GET 2xx, 1 GET 4xx, 1 DELETE 2xx | used 69; remaining 5481 |
| [#3567](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48963213417) | 48963213417 | `gateway.instance.qualify` / GH-022 | 10 | 3890 ms | 10 GET 2xx | used 63; remaining 5487 |
| [#3570](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48963521808) | 48963521808 | `gateway.instance.qualify` / GH-022 | 10 | 2889 ms | 10 GET 2xx | used 71; remaining 5479 |
| [#3571](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48963635336) | 48963635336 | `rest.refs.delete` / GH-005 | 11 | 4506 ms | 11 GET 2xx | used 74; remaining 5476 |
| [#3573](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48963830983) | 48963830983 | `rest.tags.create` / GH-007 | 6 | 2235 ms | 3 GET 2xx, 1 GET 4xx, 2 POST 2xx | used 86; remaining 5464 |

Across these ten artifacts, the instrumented App client recorded **128 API requests** and **50.1 seconds** of aggregate request elapsed time. These samples cover four operation classes, not a controlled same-workload benchmark.

## Observations

- GH-005 branch-ref deletion preflight ranged from 11 to 20 App API requests and 4.5 to 9.6 seconds in six samples. Three samples reached one successful DELETE; three were read-only preflight paths.
- GH-022 Gateway instance qualification used 10 GET requests and 2.9 to 3.9 seconds in each of two samples.
- GH-007 tag creation used six requests (three successful GETs, one preflight GET 4xx, and two successful POSTs) in 2.2 seconds.
- GH-012 repository metadata read used one GET in 319 ms.
- The observed 4xx responses are represented separately from successful calls; no 429/rate-limit response appears in these ten artifacts.

## Measurement boundaries

- `request_count` and route groups count target-operation API calls made through the instrumented GitHub App installation client, including preflight 4xx responses.
- These counts do **not** include the `actions/create-github-app-token` token-mint action's internal traffic, the queue scanner's `GITHUB_TOKEN` calls, or other workflow/control-plane API traffic.
- The `core` `limit`, `remaining`, `used`, and `reset` values are response-header snapshots for the installation token's aggregate rate-limit bucket at capture time. They are **not** per-operation deltas and must not be attributed to the single operation. Reset timestamps differ across samples, so snapshots must not be summed or compared as one continuous window.
- Artifacts contain normalized method, route family, status class, timing, capability, and allowlisted rate-limit dimensions. They intentionally omit credentials, raw URLs, query strings, refs, and repository names.
- Ten samples establish that instrumentation works across multiple operation families. They do not establish maximum throughput, sustainable concurrency, or a quota budget. Continue collecting representative artifacts under known installation identities and controlled workloads before setting capacity thresholds.
