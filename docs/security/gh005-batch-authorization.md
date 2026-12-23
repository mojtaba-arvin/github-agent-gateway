# GH-005 Batch Authorization

## Purpose

Single-ref `rest.refs.delete` continues to delete one branch ref per Issue Inbox execution. For large public-repository cleanups, the dedicated GH-005 batch workflow consumes one closed authorization record and retires up to 100 refs in one workflow run. It performs shared inventory once, validates each ref independently, and records an independent terminal outcome for every ref.

Batch authorization is scoped to one public target repository and does not replace live branch checks. Batch execution is non-atomic and reports partial completion explicitly.

## Authorization record

Create the authorization record as an Issue in the Gateway repository, authored by the trusted owner, and close it before dispatch. Then create one owner-authored `workflow.dispatch` Gateway request targeting `.github/workflows/gateway-branch-cleanup-batch.yml` on `main`, with `authorization_issue_number` and `authorization_sha256` inputs. Set `request_id_input`, `source_issue_number_input`, `actor_id_input`, and `actor_login_input` so the protected dispatcher injects the source request and trusted human identity.

The complete Issue body must use this exact marker followed by one JSON object:

```text
gateway-authorization:v1
{
  "schema_version": 1,
  "batch_id": "gh005-cleanup-20261214-example-01",
  "target_repository": "owner/repository",
  "default_branch": "research/reboot-core",
  "expected_default_branch_sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "non_atomic_sha_preflight_acknowledged": true,
  "refs": [
    {
      "ref": "heads/docs/obsolete-branch",
      "expected_sha": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
      "disposition": "DELETE"
    },
    {
      "ref": "heads/fix/unwanted-branch",
      "expected_sha": "cccccccccccccccccccccccccccccccccccccccc",
      "disposition": "DISCARD"
    }
  ]
}
```

Contract:
- `schema_version` is exactly `1`.
- `batch_id` is a unique 8–128 character safe identifier.
- `target_repository`, `default_branch`, and `expected_default_branch_sha` bind the authorization to one repository state. The public Gateway Inbox accepts public targets only; private targets must use a private Gateway deployment and inbox.
- `non_atomic_sha_preflight_acknowledged` must be `true`. GitHub's ref-delete endpoint does not support conditional SHA deletion, so the SHA preflight and delete retain a small race window.
- `default_branch` is the exact live Git branch name; safe nested names such as `research/reboot-core` are supported, while unsafe Git ref components are rejected.
- `refs` contains 1–100 unique branch refs for the dedicated batch workflow. Each entry includes `ref`, exact `expected_sha`, `disposition`, `lifecycle_evidence` naming the exact ref and SHA, and `confirm_no_linked_issue_work: true`; `DISCARD` additionally requires `confirm_unique_content_discard: true`. The legacy child-request mode retains its per-child parameter contract.
- The authorization Issue must be closed, must not be a pull request, and must be authored by the trusted Gateway owner.
- Compute SHA-256 over the exact UTF-8 Issue body, including the marker and newline. Do not normalize whitespace or reserialize the JSON before hashing.

## Execution modes

For large reviewed cleanups, use the canonical [single-run GH-005 batch workflow](../reference/gateway/branch-cleanup-batch.md). One owner-authored `workflow.dispatch` request admits one batch of up to 100 refs in one public target repository, mints one target-repository-scoped App token after verifying the injected Gateway App and owner identities, performs shared inventory once, and returns a per-ref terminal result from one workflow run. This is the preferred path for bulk retirement; do not create N child Issues for N branches.

### Per-ref Issue Inbox compatibility mode

The original child-request mode remains supported for small or independently scheduled work. Create one ordinary `rest.refs.delete` Gateway request per branch. Every child request carries the same authorization Issue number, body digest, and reviewed default-branch name:

```json
{
  "batch_authorization_issue_number": 1234,
  "batch_authorization_sha256": "<64 lowercase hexadecimal characters>",
  "batch_authorization_default_branch": "research/reboot-core"
}
```

The existing GH-005 fields must still identify the exact child ref, expected branch SHA, expected default-branch SHA, and matching disposition. `lifecycle_evidence` must explicitly repeat the branch name (without the `heads/` prefix) and the full expected branch SHA; the structured fields alone do not satisfy this evidence check. Use a sentence such as `Exact target ref heads/fix/obsolete-branch at expected SHA <40-character-sha>.` Include the preservation/discard rationale and dependency-scan result in the same bounded evidence string. For `DISCARD`, the child request must also include `confirm_unique_content_discard: true`, even when owner standing authorization is present. This boolean is an evidence-backed agent attestation after the unique-path review, not a request for repeated user approval.

The queue verifies the closed authorization Issue, actor identity, exact body digest, target repository, default branch, default-branch SHA, acknowledgement, unique ref inventory, and exact child ref/SHA/disposition membership before leasing or dispatching Apply. An invalid or unverifiable record is quarantined for manual review and is never dispatched. The trusted queue marker records the authorization Issue, batch ID, target, default SHA, and digest.

The Apply executor then independently checks the live default-branch name and SHA and performs all existing GH-005 guards: branch protection and rulesets, open PR references, linked Issue work, active workflows, unique tree content, immediate SHA revalidation, deletion, and read-after-delete verification. Issue references are matched as complete branch/ref tokens and complete SHA tokens; a branch name that is only a prefix of another branch (for example, `fix/foo` versus `fix/foo-rebased`) is not treated as a dependency.

## Lifecycle semantics

- One authorization record covers the exact reviewed batch; do not ask the user to acknowledge the same non-atomic limitation separately for every branch.
- One child request and one terminal result are still required per branch. A child outside the record is rejected; it cannot inherit authorization from a sibling.
- A failure or stale precondition on one child does not authorize or block a different child. Re-evaluate each child independently.
- Changes to the target repository, default branch SHA, branch SHA, ref, or disposition require a new authorization record.
- A single-ref GH-005 request may omit batch fields and continues to use the existing explicit single-ref contract. Do not describe such a request as batch-authorized.

## Machine-maintained state indexes

The GH-005 open-Issue dependency scan ignores only Issues authored by `github-actions[bot]` that carry one of the exact machine-state labels `bootstrap:state` or `gateway:state`. These Issues are indexes, not user-owned lifecycle work; they may list orphaned branch refs and SHAs as part of reconciliation. The exception is deliberately narrow: human-authored Issues with those labels and bot-authored Issues without one of those labels remain blockers. Open PRs, ordinary Issues, linked work, and all other GH-005 preflight guards remain unchanged.


## Owner standing authorization (v1)

For the exact owner and target repositories covered by the protected `config/owner-standing-branch-policy.json`, Gateway computes an internal attestation from the authenticated actor ID/login and target owner, pinned to the policy version and SHA-256 digest. No user-authored batch authorization Issue is needed; agents must not send batch Issue fields or repeated no-linked-work/race acknowledgements. Gateway's queue records the attestation, and Apply recomputes it from protected configuration before execution. The non-atomic SHA-preflight/delete limitation is acknowledged once by policy. Every child still receives the independent live GH-005 preflight and terminal read-back described above. This policy does not expand target scope, override protections, or authorize ambiguous loss of useful unique content. See [Owner Standing Authorization](owner-standing-branch-lifecycle-authorization.md).
