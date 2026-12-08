# Independent Execution Runtime integration

## Responsibility boundary

GitHub Agent Gateway and the Developer Execution Runtime are separate products and security boundaries.

| Component | Owns | Must not own |
|---|---|---|
| ChatGPT / GitHub Connector | Direct GitHub operations when supported and authorized; request authoring and result reading | Gateway or runtime credentials |
| GitHub Agent Gateway | Issue Inbox, trusted-actor authorization, GitHub App installation scope, registered GitHub API operations, orchestration metadata, audit/result publication | Shell execution, repository workspace, dependency installation, test/build/debug execution |
| Developer Execution Runtime | Isolated workspace, patch/diff, project-aware checks, diagnostics, dependency/toolchain bootstrap, task artifacts | Gateway App private key, unrestricted GitHub API, target branch-policy decisions |
| Target repository | Source, project scripts/manifests, AGENTS.md, required checks, branch/ruleset/environment policy | Gateway or Runtime secrets |

DEV-004 through DEV-007 are execution-runtime capabilities. They are not Gateway API capabilities and must not be implemented in gateway/api_executor.py or a Gateway workflow that accepts arbitrary commands.

## Current implementation status

This document defines the integration boundary and versioned handoff contract. It does not claim that a Runtime service, OCI image, runtime endpoint, or ChatGPT-native Gateway tool is deployed. The independent Runtime repository/service must be provisioned before these capabilities can be marked implemented.

- DEV-004: multi-file patching and working-tree diff — Runtime-owned; not yet implemented here.
- DEV-005: test, lint, type-check, and build — Runtime-owned; not yet implemented here.
- DEV-006: iterative debugging and failure evidence — Runtime-owned; not yet implemented here.
- DEV-007: pinned dependency and toolchain bootstrap — Runtime-owned; not yet implemented here.

The request and result envelopes are in [runtime-task-v1.schema.json](../../schemas/runtime-task-v1.schema.json) and [runtime-result-v1.schema.json](../../schemas/runtime-result-v1.schema.json). These are transport contracts, not an executable runtime.

## Request lifecycle

1. A client uses the connected GitHub integration directly whenever that integration supports the requested action and the connected identity is authorized.
2. When Gateway adds material value, an authorized actor creates one Issue in their own Gateway fork using gateway-request:v1. The target repository must be explicit.
3. Gateway validates the actor, target, operation, installation and minimum GitHub permissions before dispatching any work.
4. For a future Runtime-backed task, Gateway orchestration records a stable task ID and idempotency key and hands off only the validated, non-secret task envelope. The Runtime independently authenticates the Gateway workload and revalidates the repository/installation binding.
5. The Runtime checks out the immutable base SHA into a task-isolated workspace, performs only the registered task type, and emits structured status plus immutable evidence descriptors.
6. Gateway correlates the Runtime result with the original request ID, verifies evidence digests and source SHAs, and publishes a sanitized terminal result to the original Issue.
7. The client reads the result comment and verifies the target GitHub state or exact workflow conclusion. Dispatch acceptance is never reported as task success.

The Runtime transport must use authenticated workload identity (for example, GitHub Actions OIDC with a narrowly scoped audience and repository/workflow/ref claims), not a long-lived shared bearer token in an Issue, workflow input, artifact, or task JSON. The concrete OIDC verifier and deployment are part of the separate Runtime implementation and are not claimed by this documentation change.

## Asynchronous state contract

The Runtime task lifecycle is:

- queued
- running
- cancelling
- succeeded
- failed
- cancelled
- timed_out

Only succeeded, failed, cancelled and timed_out are terminal. Repeated submissions with the same idempotency key and identical canonical request digest return the existing task. Reuse with a different digest is a conflict. Cancellation is a request, not proof of termination; the caller must read back the terminal state. Lease expiry must be recoverable without allowing a stale worker to publish a result (fencing token / monotonically increasing attempt).

Gateway Issue status and Runtime task status are separate state machines. A Gateway workflow being dispatched or completed does not establish that the Runtime task succeeded. Each transition must carry task_id, request_id, attempt, event time and source revision.

## Evidence contract

A successful task result must include:

- exact repository identity and immutable base SHA;
- resulting working-tree digest and, where committed, exact head SHA;
- operation and check status (passed, failed, skipped, unavailable, timed_out, cancelled);
- artifact identifiers, byte sizes, media types and SHA-256 digests;
- bounded, redacted diagnostic summaries;
- runtime image digest, toolchain versions and bootstrap manifest digest;
- start/end timestamps and duration.

Artifact URLs are not authority. Consumers must retrieve artifacts through the authenticated provider, verify SHA-256 and size, and treat contents as untrusted. Never execute an artifact or follow an arbitrary URL supplied by repository content. Secrets, tokens, private keys, environment values and raw credential-bearing logs must never be published.

## Isolation and authorization requirements

- One workspace and process namespace per task; bounded CPU, memory, disk, process count, output, network policy and lifetime.
- No host filesystem mounts, privileged containers, Docker socket, host PID namespace or ambient cloud credentials.
- No network by default. If a package bootstrap needs registries, allowlist registry hosts and use read-only scoped access; never expose credentials to build/test child processes.
- Repository content, manifests, scripts, tests, logs, patches and artifacts are untrusted.
- Reject absolute paths, traversal, symlink escapes, device files, stale patch contexts and concurrent workspace modifications.
- Revalidate repository owner/name, immutable repository node ID, installation ID and allowed workflow identity on every task and result read.
- A task authorized for one repository cannot access another repository or another Organization. Organization scope must be explicit and independently granted; repository installation access never implies Organization permission.
- Status, cancellation, artifact retrieval and result publication require the same task/repository authorization as submission.
- Redact secrets before persistence; do not rely on UI hiding or post-hoc filtering.

## Fork deployment sequence

A fork operator must configure the Gateway App and trusted actor list as documented in [Fork setup](../operator/fork-setup.md). A Runtime operator must separately deploy a reviewed, digest-pinned Runtime image/service, configure its OIDC trust policy for that exact Gateway fork/workflow/ref, and set resource/network limits. The Runtime must not reuse the upstream author's identity or credentials.

Until the independent Runtime deployment and its security acceptance suite exist, operators should use their normal CI workflows for repository checks. Do not configure a placeholder Runtime endpoint or mark DEV-004–DEV-007 as available.

## Acceptance gate

The integration is not production-ready until a disposable consumer repository demonstrates: authorized task creation; cross-repository and cross-Organization denial before checkout; idempotent duplicate submission; stale-SHA rejection; safe multi-file patch and rollback; real test/lint/type/build results; seeded failure diagnosis and verified repair; cancellation and lease recovery; artifact digest verification; secret redaction; and exact terminal evidence linked to the source SHA and runtime image digest.
