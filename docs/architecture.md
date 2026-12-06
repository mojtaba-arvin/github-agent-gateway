# GitHub Agent Gateway architecture

## Repository boundaries

This repository is the public, versioned implementation package. It is not the privileged inbox. The private mojtaba-arvin/commands repository is the control repository and owns command Issues, trusted actor/repository policy, the GitHub App private-key secret, and ingress/scheduler workflows. The private caller invokes this repository's reusable workflows at an immutable reviewed commit SHA.

## Request lifecycle

1. An authorized assistant submits a strict JSON command as an Issue in the private inbox. Public Issues/comments are never privileged ingress.
2. A private ingress workflow reads GitHub's immutable numeric actor ID and parses the JSON envelope. The body is untrusted data.
3. The private scheduler serializes claims using one Actions concurrency group and selects the highest effective priority from queued records. P0-P3 with aging prevents indefinite starvation.
4. The private workflow mints a short-lived GitHub App installation token scoped to the exact target repository and minimum permissions, then calls this repository's reusable workflow at a pinned SHA.
5. The reusable workflow validates the command actor against the authenticated caller actor and checks trusted numeric-ID and repository/operation allowlists.
6. The executor performs only hard-coded GitHub REST operations. Operations needing Git/shell/build/test use repository.dispatch with a bounded task envelope. The target workflow runs with its own minimal GITHUB_TOKEN; it never receives the central App token.
7. The private control repository records state, request fingerprint, idempotency marker, timestamps, run URL, result, and redacted errors in the Issue thread/labels.
8. Reconciliation scans stale claimed/running requests and safely requeues only when the operation's idempotency/read-back guard permits it.

## Delivery semantics

GitHub Issue labels/comments do not provide compare-and-swap or multi-resource transactions. The implementation therefore promises at-least-once delivery with idempotent handlers and read-after-write verification, not exactly-once execution. A serialized scheduler reduces claim races, but it does not turn GitHub Issues into a transactional database. Every executor must check a stable idempotency marker before mutation and verify the resulting resource after an ambiguous timeout.

## Execution classes

- Connector-direct: use the assistant's GitHub connector for supported API operations; consumes no Actions runner.
- Gateway API: reusable workflow performs one allowlisted REST mutation using a short-lived App token.
- Target execution: repository-local workflow for operations that truly need checkout, shell, build, or tests. Central credentials are never forwarded.

## Concurrency and priority

GitHub Actions concurrency has no priority or preemption. The scheduler uses concurrency group agent-gateway-scheduler with queue max and a single active scheduler; it selects priority from the durable queue. P0 > P1 > P2 > P3; every 60 minutes queued work ages up one tier. This prioritizes the next selected command, not a running job, and does not reserve account-wide runner capacity. Heavy target jobs have a separate bounded concurrency group. Do not cancel required CI to make room.

## Trust boundaries

- Only the private control repository can invoke privileged reusable workflows with the App token.
- Actor identity is numeric github.actor_id, checked against a centrally configured allowlist.
- Repository and operation allowlists are default-deny.
- No arbitrary shell, arbitrary URL, arbitrary GraphQL, or user-selected workflow filename is accepted.
- Do not use pull_request_target to execute untrusted code with secrets.
- The target workflow receives only a validated task envelope and its own read-only token.
- Logs and audit comments are redacted; never print credentials or authorization headers.
