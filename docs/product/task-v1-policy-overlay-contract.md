# Task-v1 runner-temporary policy overlay contract

This contract is introduced by Gateway v0.2.0. It is an optional extension to the existing Task-v1 workflow; repositories that do not install a runtime overlay continue to use their checked-out canonical `.github/agent-policy.json`.

## Policy-path lifecycle

1. The workflow checks out the protected default branch and captures the SHA-256 of `policy/.github/agent-policy.json`.
2. Gateway authenticates any central-Gateway workflow dispatch against the exact source Issue, request ID, target repository, and requester identity.
3. An adopted Bootstrap-managed Personal-owner overlay may create only `$RUNNER_TEMP/agent-policy.runtime.json`. It must not write over the canonical policy.
4. The Gateway resolver verifies that the canonical policy still has the captured SHA-256. If the exact runtime file exists, it must be a regular, non-symlink JSON object directly under `RUNNER_TEMP`; otherwise the resolver selects the canonical policy.
5. The Task-v1 parser receives the resolved path through `GATEWAY_POLICY_PATH`.

The resolver fails closed if the canonical policy changes, the runtime path is a symlink, the runtime JSON is malformed, or the file is outside the exact runner-temporary location. The existing Task-v1 parser remains responsible for validating the complete policy schema and owner boundary.

## Compatibility

- Existing consumers without the Bootstrap overlay retain the canonical policy path and the existing `inspect`, `test`, and `build` task allowlist.
- The workflow continues to require `contents: read`; this extension adds no credentials, secrets, write permissions, or new task types.
- The Bootstrap-managed overlay remains a single bounded `BEGIN/END BOOTSTRAP-MANAGED TASK OWNER OVERLAY` block. Its normalization digest must not exclude or weaken Gateway provenance checks, policy-path resolution, or canonical-policy integrity checks.
- Bootstrap v0.2.2 remains immutable and must not be modified to consume this contract. The compatible consumer update is the runner-temp overlay change from Bootstrap PR #847 after it is rebased onto the Gateway v0.2.0 template, passes its exact-head policy gate, and is published as the next immutable Bootstrap release (v0.2.3).
- The compatibility pair is therefore Gateway v0.2.0 plus Bootstrap v0.2.3. Consumers must pin both immutable source revisions; they must not rely on a moving branch or silently upgrade the existing v0.2.2 workflow.

## Validation

Gateway tests cover canonical fallback, runtime selection, canonical-file immutability, symlink rejection, malformed runtime JSON, and workflow step ordering. Bootstrap must additionally verify that its overlay step writes the exact runtime filename and that its normalized workflow matches the Gateway v0.2.0 template.
