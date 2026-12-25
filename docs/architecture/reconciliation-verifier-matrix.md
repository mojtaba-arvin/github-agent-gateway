# Gateway operation reconciliation verifier matrix

## Purpose

Executor read-after-write checks prove that an operation completed while the executor is still running. They do not replace reconciliation after the executor, result publication, or source-Issue update becomes ambiguous.

Reconciliation is a separate, bounded, read-only process. It may inspect public target state only after the target repository is independently verified as public. It must bind every observation to the immutable request identity and exact operation parameters. An unavailable or mismatched read-back is unresolved, never success.

## Registered read-only verifiers

| Operation family | Required read-back | Resolved outcome | Retry policy |
|---|---|---|---|
| `workflow.dispatch` | Exact target run ID when available; otherwise exact workflow metadata plus a complete, bounded (≤1,000 runs) `workflow_dispatch` inventory correlated by request ID, workflow path, event, and target ref. A zero-match result requires a complete inventory and a 10-minute consistency window. | `dispatch_confirmed` or proven `no_target_mutation` | Never redispatch an ambiguous or already-correlated run; inventory absence does not itself authorize retry |
| `rest.pull_requests.update_branch` | Exact PR, head ref/SHA, base ref/SHA, and complete compare read-back | Update applied or exact HTTP 422 rejection | No automatic retry |
| `rest.refs.delete` | Exact named ref absence plus pinned default-branch SHA and lifecycle evidence | Ref deletion confirmed or no reachable change | No automatic retry |
| `rest.request` (`PUT /immutable-releases`) | Exact `enabled` boolean on the public target | Requested postcondition present or absent | No automatic retry |
| `rest.releases.create` | Release-by-tag metadata (`tag_name`, name, notes, draft, prerelease) plus exact annotated/lightweight tag target SHA | Release creation confirmed | No automatic retry |
| `bootstrap.adoption` | Registered blob-only partial-write evidence and exact destination default-branch read-back | No reachable change or verified adoption postcondition | No automatic retry |
| `bootstrap.self_adoption` Preview | Terminal no-write result, zero operations, and empty mutation journal | Preview-only no-mutation outcome | No automatic retry |
| `rest.releases.publish_from_workflow` | Exact workflow, run, immutable tag, release, artifact, and source SHA evidence | Published release or narrowly proven safe retry | Retry only when the release-specific verifier explicitly returns `RELEASE_WORKFLOW_SAFE_TO_RETRY` and binds the predecessor Issue |

The verifier for `rest.releases.create` requires the executor result to preserve the exact peeled target commit SHA. A matching release name alone is not sufficient.

A missing executor `run_id` is not treated as proof that no target dispatch occurred. The verifier resolves the target workflow metadata, paginates its public workflow-dispatch inventory up to 1,000 runs, and requires complete pagination with a stable first-page re-read. Exactly one request-ID match must also match workflow ID/path, event, and ref; zero matches resolve only after the consistency window; duplicates, mismatches, permission errors, and incomplete inventories remain unresolved.

## Fail-closed operations without a registered verifier

The following registered mutation families do not currently have a generic reconciliation verifier. If result publication is lost or the outcome is otherwise ambiguous, they remain `RESULT_UNCONFIRMED` / `unresolved` and require owner review. The absence of a verifier is not permission to replay:

- Labels: create, update, delete.
- Tags: create, delete.
- Releases: update, publish, delete, asset upload, artifact asset upload, and bundle publication.
- Deployments and deployment statuses: create, delete, cleanup.
- Environments: create and delete.
- Repository metadata, auto-merge settings, merge settings, and default-branch changes.
- Process-pause variables and GraphQL mutations.
- Any future operation not explicitly listed in the registered-verifier table.

Adding a verifier requires all of the following before it can authorize a resolved outcome:

1. Exact request/target/operation identity and immutable input binding.
2. A bounded GET-only read-back with explicit handling of 404, 403, rate limits, incomplete pagination, and eventual consistency.
3. Tests for exact success, mismatch, absent resource, partial mutation, and unavailable read-back.
4. An explicit retry policy. The default is `retry_authorized: false`; a verifier must never infer retry safety from a timeout or missing result comment.

## Operational invariants

- A correlated workflow dispatch means Gateway delivery completed; it does not mean the target workflow succeeded.
- Read-back failures do not authorize a second mutation.
- Private targets are not probed by the public reconciliation path.
- Reconciliation does not mutate target repositories.
- A manual-review or unresolved record is preserved until new evidence changes the diagnosis.
