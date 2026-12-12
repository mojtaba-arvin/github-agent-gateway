# Gateway queue capacity baseline

**Captured:** 2026-12-12  
**Gateway revision:** `3c24b656359ada656e6780010740f0654462057b`  
**Scope:** scheduled/continuation runs of `.github/workflows/gateway-inbox-queue.yml`, job `discover`, with `QUEUE_SCAN_MODE=active_queue`.

This is an observed baseline from GitHub Actions job logs, not a performance claim or an App-installation quota measurement.

## Samples

| Workflow run | Discover job | Elapsed | Issues scanned | Comment pages | API reads | API writes | API calls | Selected |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 48954064712 | 150567804781 | 24.12 s | 101 | 59 | 64 | 12 | 76 | 3 |
| 48954249527 | 150568404070 | 22.68 s | 99 | 57 | 61 | 11 | 72 | 2 |
| 48954397046 | 150568872552 | 23.65 s | 98 | 56 | 59 | 8 | 67 | 2 |
| 48954569162 | 150569418123 | 28.53 s | 99 | 57 | 60 | 8 | 68 | 2 |
| 48954795667 | 150570170366 | 31.18 s | 102 | 60 | 64 | 10 | 74 | 4 |

Across these five samples:

- Comment pagination accounted for 56–60 read calls per scan and 12.4–17.9 seconds of measured comment-fetch time.
- Total API traffic was 67–76 calls per scan; 59–64 were reads and 8–12 were writes.
- Two or three HTTP errors per scan were explicitly handled; no unhandled API errors, transport errors, or rate-limit responses were reported.
- 98–102 Issues were indexed, while 56–60 active-queue Issues had their comment inventories read. The difference is mostly non-request or otherwise ineligible records, not 32 Manual Review requests.
- The oldest selected request waited 355–452 seconds in these samples.

## Quota boundary

The queue scanner's environment uses `github.token` (`GITHUB_TOKEN`/workflow token) and its logged API calls are **not** a measurement of the Gateway GitHub App installation-token quota. Apply jobs mint/use installation-scoped App tokens for target operations; those calls must be instrumented and reported separately, including installation ID, request category, response status, and rate-limit headers where available. Never infer App quota consumption from the queue scanner's API-call counters.

## Optimization guardrails

1. Do not skip historical comment pages merely because the latest page lacks a marker: a valid Gateway marker or result can be older than subsequent human comments.
2. Do not treat issue labels, cached summaries, or search-index snapshots as Apply authorization. Apply must retain exact live-boundary duplicate and replay validation.
3. A proposed scanner optimization must be tested against fixtures with old markers, later human comments, multiple result comments, pagination boundaries, malformed markers, and conflicting terminal results.
4. Compare at least five equivalent post-change runs against the samples above. Report median and p95 elapsed time, comment pages, API reads, and API calls. Keep the queue's no-replay and fail-closed behavior unchanged.

## Evidence links

- [Run 48954064712](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48954064712)
- [Run 48954249527](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48954249527)
- [Run 48954397046](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48954397046)
- [Run 48954569162](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48954569162)
- [Run 48954795667](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48954795667)
