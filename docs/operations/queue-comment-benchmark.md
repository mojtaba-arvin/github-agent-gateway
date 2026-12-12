# Queue comment-read benchmark

The `Gateway Queue Comment Benchmark` workflow is a read-only, controlled comparison of the old REST-only comment retrieval strategy and the current batched GraphQL strategy with complete REST fallback.

## Method

- Select a fixed cohort of 56 closed Gateway request Issues whose comments contain a durable `gateway-queue:v1` marker.
- Exclude pull requests and open Issues. The benchmark never changes labels, queue markers, or target repositories.
- Run five sequential iterations against the same cohort.
- Baseline: fetch every Issue's complete comment history through REST pagination.
- Optimized: fetch recent comment windows in GraphQL batches of at most five Issues. Use complete REST pagination whenever the queue marker is absent from the recent window, older history exists, or GraphQL is incomplete.
- Compare exact comment IDs and SHA-256 digests of comment bodies for every Issue. Any mismatch fails the workflow.
- Report median and p95 elapsed time, total comment-read requests, GraphQL batch count/cost, REST fallback pages, GraphQL errors, and rate-limit responses.

## Privacy and safety

- The workflow has only `contents: read` and `issues: read` permissions.
- It refuses non-GET REST calls and performs GraphQL queries only.
- It does not emit Issue numbers, request IDs, comment bodies, or repository/target names. The artifact contains aggregate metrics and a SHA-256 cohort fingerprint only.
- The aggregate JSON artifact is retained for 30 days.
- Search is used only to select a benchmark cohort; it is not used for queue authorization, duplicate validation, or Apply admission.

## Interpretation

This historical closed-Issue cohort provides a same-fixture comparison of comment retrieval cost and verifies exact data parity. It is not a measurement of live active-queue throughput. The scheduled five-minute active queue scan and the targeted result-event path must be measured separately from the benchmark.
