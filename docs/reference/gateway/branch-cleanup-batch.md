# Gateway batch branch cleanup

This owner-authorized workflow is the bounded path for cleaning a large set of obsolete branches without spending one REST installation-core preflight per branch.

## Authorization

Create a closed owner-authored issue whose body starts with gateway-authorization:v1 and contains:

- target_repository, default_branch, and the exact expected_default_branch_sha;
- non_atomic_sha_preflight_acknowledged: true;
- a unique refs entry for every branch, including its exact head SHA, disposition, and lifecycle evidence;
- confirm_no_linked_issue_work: true for every entry;
- for DISCARD, confirm_unique_content_discard: true;
- for an explicitly retained open issue that is only an investigation record, linked_issue_number on that entry.

The owner command is a separate issue comment containing the SHA-256 digest of the complete issue body:

    gateway-branch-cleanup-batch:v1
    sha256=<64 lowercase hex characters>

The workflow verifies the issue is closed and owner-authored, verifies the body digest, and rejects duplicate or malformed refs.

## Safety checks

Before any mutation, the workflow verifies the exact default-branch SHA, exact branch SHAs, unprotected status, no open PR head/base references, no active Actions runs, and no open issue references other than a specifically declared investigation issue. DELETE requires an exact merged-PR proof for the branch head SHA. DISCARD requires explicit owner confirmation and lifecycle evidence.

All refs are re-read immediately before mutation. The workflow then issues one GraphQL mutation containing one deleteRef field per authorized ref and performs a GraphQL read-back to verify every ref is absent. If preflight fails, no refs are deleted. If the mutation is partial, the workflow reports the exact refs still present.

## Quota isolation

Repository, PR, issue, branch-protection, and Actions inventory reads use the run-scoped GITHUB_TOKEN. Ref enumeration and deletion use the Gateway App token through GraphQL, so a depleted REST installation core quota does not strand a large cleanup batch. The workflow checks GraphQL remaining quota before mutation and makes no changes if the batch cannot be completed safely.
