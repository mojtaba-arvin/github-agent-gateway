# Gateway reconciliation

Gateway reconciliation is a bounded, read-only lifecycle for requests whose terminal result cannot be established from the original Apply evidence. It is not a retry mechanism and never authorizes replay.

## Stable reason codes

Every gateway-reconciliation:v1 notice carries a stable reason_code, a deterministic reconciliation_key, the immutable request identity, the evidence available, and the evidence still required. The notice also records `evidence_complete` and an explicit `missing_evidence` list. Missing values never change an unknown or partial outcome into success.

| Reason code | Meaning | Required disposition |
|---|---|---|
| REQUEST_IDENTITY_MISMATCH | Source Issue identity differs from the immutable admission record. | Verify that no queue/Apply dispatch or mutation exists; otherwise keep manual review. |
| REACHABLE_PARTIAL_WRITE | At least one accepted mutation may have changed a reachable repository object. | Keep owner-assigned; never replay. |
| UNKNOWN_MUTATION_OUTCOME | The available result does not prove whether the mutation took effect. | Keep owner-assigned; never replay. |
| READBACK_UNAVAILABLE | An accepted mutation has no usable exact read-back. | Keep owner-assigned; retry only the read, never the mutation. |
| SEMANTIC_READBACK_UNVERIFIED | A GET succeeded, but the read-back was not tied to an operation-specific postcondition. | Run a registered semantic GET verifier or keep manual review. |
| BLOB_ONLY_NO_REACHABLE_CANDIDATE | All accepted Bootstrap writes are Git blob objects, with no tree/ref/commit write. | Verify the pinned default-branch SHA before classifying. |
| UNMATCHED_WORKFLOW_DISPATCH | Dispatch may have been accepted but no unique exact child run was correlated. | Keep manual review until exact run inventory is complete. |
| CONFLICTING_TERMINAL_RESULTS | More than one incompatible terminal result exists for the same request. | Preserve all comments and require owner reconciliation. |
| NO_REACHABLE_CHANGE | Authoritative read-only evidence proves no requested reachable mutation occurred. | Close as not planned; a future attempt requires a new request and admission. |
| SEMANTIC_POSTCONDITION_VERIFIED | Exact target read-back proves the requested postcondition. | Close as completed. |

## Read-only verifier registry

The manual-review scan only probes public targets and only after a public repository metadata read confirms private=false. It performs GET requests only and does not mint a target token, create refs, dispatch workflows, or write target state.

Registered verifiers:

- **Bodyless immutable-release enable** — for rest.request PUT /immutable-releases, GET the exact endpoint and inspect the enabled boolean. true proves completion; false proves no requested postcondition is present. Any missing or malformed response remains unresolved.
- **Branch deletion** — for rest.refs.delete, first verify the pinned default-branch SHA, then GET the exact branch ref. A 404 proves deletion; the exact pre-request SHA proves no deletion occurred; a different SHA or moved default branch remains unresolved.
- **Bootstrap blob-only partial write** — require every accepted mutation to be a POST to /git/blobs, then GET the exact default-branch ref and compare it with destination_base_sha. Only an unchanged default branch proves no reachable change. Any tree, commit, ref, or other write remains a reachable partial outcome.
- **Pre-dispatch identity mismatch** — only an immutable marker with attempt=0, no queue run, no terminal result, no mutation evidence, and dispatch_authorized=true can be closed as no target mutation.
- **Malformed branch-batch authorization** — only the exact invalid-authorization failure with attempt=0, no queue run, no terminal result, and zero mutation evidence can be closed as not planned. A preview run is not an Apply run.
- **Preview-marker conflict** — conflicting preview_run markers can be closed as not planned only when attempt=0 and there is no queue run, terminal result, or mutation evidence.
- **Bootstrap preflight block** — close as not planned only when the terminal payload explicitly reports BLOCKED_EXISTING_PR_MERGE_CONFLICT, no_writes=true, writes_performed=false, zero planned operations, and no mutation evidence.
- **Workflow dispatch** — validate the request-bound run ID, run URL, workflow ID/path, event, target ref, and request ID in the run name. Read the exact run through a short-lived target-repository Actions:read App token. Only correlated success from a registered read-only workflow is closed as completed. A successful mutating workflow run still requires its own semantic postcondition verifier; failed, cancelled, mismatched, or unreadable runs remain blocked.
- **Pull-request update-branch rejection** — close as not planned only when the exact registered PUT path has one rejected HTTP 422 mutation record, accepted=false, retry_safe=true, and the typed UPDATE_REJECTED error.

Trusted result comments retain both structured JSON payloads and bounded inline mutation-evidence records. Target Actions read tokens are minted only for the exact public target repositories named by a bounded targeted reconciliation batch, and are never reused outside that repository set. Private or visibility-unknown targets are not probed from the public inbox. Unsupported operations remain owner-assigned and unresolved.

## Notice idempotency

The reconciliation identity is the SHA-256 digest of repository, request_id, request_digest, and reason_code separated by NUL bytes.

Repeated queue delivery finds the trusted gateway-reconciliation:v1 notice for the same request identity and updates it in place. It does not create another owner notification. Legacy notices without a digest are upgraded in place when their request ID matches. The queue marker and original result comments remain append-only evidence. Before creating a notice, the worker searches a bounded complete REST comment inventory (at most 10 pages / 1,000 comments); if pagination is truncated, it fails closed and does not risk creating a duplicate.

## Resolution rules

1. Verify the source Issue, immutable admission marker, exact result comment, and correlated workflow runs.
2. Classify the result with a typed reason code and explicit required-evidence list.
3. Run only a registered bounded read-only verifier.
4. Close only when the verifier returns SEMANTIC_POSTCONDITION_VERIFIED or NO_REACHABLE_CHANGE.
5. Otherwise keep the Issue open, assign the repository owner, preserve evidence, and withhold Apply.
6. A resolved no-change outcome is never replayed. A new mutation requires a new request ID, digest, preview, and queue admission.

## Metrics

Queue reports include manual-review counts by reason code, resolution outcomes, oldest and average manual-review age, a preventable-manual-review false-positive rate, and the existing queue-wait/runner-saturation measurements. The false-positive rate counts only cases resolved by authoritative no-reachable-change or semantic-postcondition evidence; reachable partial writes and unknown outcomes remain in the unresolved denominator.

## Regression cases

The test suite includes:
- Issue #13692 — pre-dispatch request identity mismatch with no Apply run or mutation evidence.
- Issue #13697 — accepted immutable-release PUT with an earlier unverified GET; reconciliation verifies the current enabled postcondition.
- Issue #13553 — nine accepted blob writes; no reachable change is inferred only after the pinned default-branch SHA is read back unchanged.
- Repeated manual-review delivery — one stable notice is updated rather than duplicated.
- Ref deletion with exact pinned default-branch and target-ref read-back, including moved-SHA and unavailable-readback fail-closed cases.
