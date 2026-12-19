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

Queue traffic is not a single credential class. The durable queue workflow uses `github.token` for Issue/Comment control-plane reads and writes, but it uses `GATEWAY_ACTIONS_READ_TOKEN` (a scoped App installation token) for Gateway Actions inventory GETs. The preview `wake_queue` job uses App installation tokens for recovery and Actions inventory; the scheduled lease-recovery workflow uses `github.token`. Only requests recorded as `credential_kind=installation` consume the shared App installation budget; `job_token` requests are a separate control-plane resource. The 2026-12-12 baseline predates the new queue/recovery artifacts and excludes these paths. New sanitized artifacts (`gateway-queue-api-usage`, `gateway-preview-wake-api-usage`, and `gateway-recovery-api-usage`) report route family, credential class, status, elapsed time, and allowlisted rate-limit snapshots separately. Never infer App quota consumption from aggregate queue API counters.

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


## Post-change GraphQL batching smoke samples

The comment-read optimization is now merged on main. It requests up to 50 comments for up to five exact Issues in one GraphQL query and uses the GraphQL window only when the trusted bot-authored `gateway-queue:v1` marker is recognized and `hasPreviousPage=false`. Missing markers, older history, malformed responses, and GraphQL failures use complete REST pagination.

| Workflow run | Gateway revision | Issues scanned | GraphQL batches | GraphQL point cost | REST comment pages / fallbacks | API calls (reads + writes) | Elapsed | Selected |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| [48966036617](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48966036617) | `8fa08826986be99572116c903a555bd93b0ba27c` | 4 | 1 | 1 | 4 / 4 | 8 (3 + 5) | 6.97 s | 2 |
| [48966483939](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48966483939) | `7d4f6bbce6372d605a40d675070d0d9957e4b1d8` | 1 | 1 | 1 | 0 / 0 | 3 (2 + 1) | 2.04 s | 1 |
| [48967916945](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48967916945) | `91efa34e2c80b13329832348b01958ee1ea7c57b` | 7 | 2 | 2 | 0 / 0 | 8 (3 + 5) | 6.70 s | 5 |

The first run exposed a live identity mismatch: GraphQL reports the Actions bot as `author.login=github-actions`, while the REST comment adapter uses `github-actions[bot]`. PR #3595 normalized only that exact actor. The next two runs demonstrate that the GraphQL path then recognized trusted markers without REST fallback.

These are smoke samples with different workloads, not a controlled same-workload before/after comparison. The seven-Issue run demonstrates batching (two GraphQL requests for seven comment windows) and the queue batch limit (five selected). Performance acceptance still requires at least five comparable post-change runs, p50/p95 elapsed and API-call comparisons, an observed older-history REST fallback, and unchanged terminal queue outcomes.

## Evidence boundary

- GraphQL comment reads use the queue workflow token, not the target GitHub App installation token.
- The one-Issue and seven-Issue samples are too small to set a capacity or concurrency budget.
- No Apply authorization, idempotency, duplicate, replay, or exact workflow-run correlation check was removed or weakened.
