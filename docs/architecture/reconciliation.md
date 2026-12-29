# Gateway reconciliation

Gateway reconciliation is a bounded, read-only lifecycle for requests whose terminal result cannot be established from the original Apply evidence. It is not a general retry mechanism and never replays an Apply. One registered release-workflow verifier may authorize a single, explicit new release request through `retry_of_issue_number`; that exception never recreates the immutable tag or the existing idempotency claim.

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
| RELEASE_WORKFLOW_SAFE_TO_RETRY | The exact annotated release tag, one terminal failed-or-cancelled tag-push run, a complete artifact-name/expiry inventory with no usable artifact, and absence of releases/drafts are verified. | Close the predecessor as not planned with `retry_authorized=true`; allow one explicit new request with `retry_of_issue_number` and the same semantic idempotency key. |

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


## Explicit release retry boundary

The `RELEASE_WORKFLOW_SAFE_TO_RETRY` verifier is intentionally narrower than ordinary reconciliation. It applies only to `rest.releases.publish_from_workflow` and requires all of the following read-only evidence:

- The predecessor Issue is closed and its immutable request identity/digest match the trusted queue record and result.
- The only accepted writes are creation of the annotated tag object and its tag ref; no workflow-dispatch mutation was attempted by the predecessor.
- The existing annotated tag has the exact requested name, message, and target commit SHA.
- Exactly one active workflow matches the requested path, and exactly one run exists for the tag: a completed, failed or cancelled `push` run for the exact tag ref, source SHA, workflow ID/path, and first attempt.
- The failed run has no usable distribution artifact: the inventory is complete, contains at most one artifact with the exact requested name, and any present artifact is expired. The target has no draft or published release for the tag.
- A trusted, closed `gateway-reconciliation:v1` receipt records `reason_code=RELEASE_WORKFLOW_SAFE_TO_RETRY`, `resolution=safe_to_retry`, `evidence_complete=true`, and `retry_authorized=true`.

The authorized follow-up is a distinct Gateway request with a new request ID and body digest, `retry_of_issue_number` pointing to the predecessor, and the identical semantic release idempotency key. Preview, claim admission, and execution independently validate the receipt. Claim admission reads and reuses the predecessor's existing idempotency tombstone; it never creates a second tombstone. Execution verifies the same annotated tag and workflow identity, ignores only the exact predecessor failed tag-push run, and dispatches at most one `workflow_dispatch` correlated to the new request. An exact correlated retry run is reused; multiple runs, an existing artifact/release/draft, a changed tag, an unreadable receipt, or any mismatch fails closed. No other reconciliation reason code authorizes replay.
If the exact published release already exists with matching tag/name/body/prerelease metadata and a complete uploaded asset inventory, reconciliation returns `SEMANTIC_POSTCONDITION_VERIFIED` with `resolution=published` and closes the predecessor as completed without authorizing retry. A draft, partial asset inventory, or unknown release state remains unresolved.

## Resolution rules

1. Verify the source Issue, immutable admission marker, exact result comment, and correlated workflow runs.
2. Classify the result with a typed reason code and explicit required-evidence list.
3. Run only a registered bounded read-only verifier.
4. Close only when the verifier returns SEMANTIC_POSTCONDITION_VERIFIED, NO_REACHABLE_CHANGE, or RELEASE_WORKFLOW_SAFE_TO_RETRY with its exact disposition.
5. Otherwise keep the Issue open, assign the repository owner, preserve evidence, and withhold Apply.
6. A resolved no-change outcome is never replayed. The release exception permits only the distinct, explicitly admitted follow-up described above; every other new mutation requires a new request ID, digest, preview, and queue admission.

## Metrics

Queue reports include manual-review counts by reason code, resolution outcomes, oldest and average manual-review age, a preventable-manual-review false-positive rate, and the existing queue-wait/runner-saturation measurements. The false-positive rate counts only cases resolved by authoritative no-reachable-change or semantic-postcondition evidence; reachable partial writes and unknown outcomes remain in the unresolved denominator.

## Regression cases

The test suite includes:
- Issue #13692 — pre-dispatch request identity mismatch with no Apply run or mutation evidence.
- Issue #13697 — accepted immutable-release PUT with an earlier unverified GET; reconciliation verifies the current enabled postcondition.
- Issue #13553 — nine accepted blob writes; no reachable change is inferred only after the pinned default-branch SHA is read back unchanged.
- Repeated manual-review delivery — one stable notice is updated rather than duplicated.
- Issue #15167 — exact failed release tag-push, immutable annotated tag, zero artifacts/releases, trusted safe-retry receipt, same-key claim reuse, and one correlated workflow-dispatch retry.
- Ref deletion with exact pinned default-branch and target-ref read-back, including moved-SHA and unavailable-readback fail-closed cases.


## Targeted re-diagnosis of finalized unconfirmed receipts

A manual workflow dispatch may select one exact closed `gateway-result-unconfirmed` Issue for a fresh operation-specific read-only diagnosis after a verifier is added or corrected. This exception is limited to the exact supplied Issue number; scheduled manual-review scans do not reopen or sweep closed receipts. The diagnosis may update the reconciliation receipt, but it does not reopen the request, replay a mutation, or authorize Apply by itself. A retry is permitted only when the latest reconciliation receipt explicitly sets `retry_authorized: true`, the target read-back proves the safe retry condition, and the original semantic idempotency key is preserved.

### Issue update postconditions

The generic REST verifier supports only a narrow issue-close contract for `PATCH /issues/{issue_number}`: `state=closed`, `state_reason=completed|not_planned`, and an optional exact `labels` set. Reconciliation performs a fresh public GET of the exact issue endpoint and verifies every requested field. Unsupported body fields, unavailable read-back, or any mismatch remain unresolved with retry disabled. This verifier does not authorize or replay a mutation.
