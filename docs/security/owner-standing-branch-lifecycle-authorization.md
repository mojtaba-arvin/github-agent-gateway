# Owner Standing Authorization: Autonomous Branch Lifecycle

## Status and scope

This contract records the repository owner's standing instruction for autonomous branch lifecycle operations across repositories owned by `mojtaba-arvin`. It applies only to repositories whose canonical owner is exactly `mojtaba-arvin`; it does not apply to organizations, forks owned by other accounts, collaborators' repositories, or private targets routed through a public Inbox.

The policy is versioned as `owner-branch-lifecycle-authorization:v1`. Its source is the owner's explicit instruction recorded for Gateway Issue #7897. Gateway is the policy enforcement point; Bootstrap and consumer agents must consume this contract rather than inventing per-repository confirmation steps.

## Standing authorization granted

For an in-scope repository, the owner authorizes agents and Gateway to complete ordinary branch lifecycle work without asking for per-branch, per-batch, or repeated confirmation:

- Create/reuse issue-linked branches and reviewed PRs; update, repair, test, review, and merge wanted work when the target repository's normal protections and required checks pass.
- Close obsolete PRs when the evidence establishes that the work is superseded or no longer needed.
- Delete terminal non-default, non-protected branches when the exact ref/SHA is revalidated, complete inventories show no active dependency, and all GH-005 preflight guards pass.
- Accept once, at policy enrollment, that GitHub's ref-delete endpoint has no atomic compare-and-delete operation. The SHA preflight/delete race is therefore non-zero; this is not atomicity and must never be represented as such.
- Have Gateway generate and pin its own internal per-repository/per-batch authorization records and GH-005 child requests. Agents must not ask the owner to author, close, hash, or acknowledge these internal records.

This standing authorization is not permission to discard useful or ambiguous work. Unique wanted changes must be ported to a normal PR and merged after required checks. Unique content may be discarded only when evidence proves it is already present in the default branch or a durable record, or objectively obsolete/duplicated and no longer wanted under the stated task. Ambiguous unique content is preserved while investigation and unrelated work continue.

## Mandatory safety invariants

Standing authorization never overrides:

1. The default branch, protected branches, rulesets, required reviews, required checks, environment protections, or repository-local stronger controls.
2. The exact full ref and 40-character expected SHA; re-read immediately before delete and abort/reclassify if it changed.
3. Complete branch and open-PR inventories, direct PR-head ref lookups, and active workflow/checkpoint/dependency checks.
4. Serial mutation per target repository/ref, idempotent request handling, and authoritative read-after-delete verification.
5. The privacy boundary: public Gateway Inbox receives only positively verified public target metadata. Private or unknown targets use a configured private Gateway or remain queued without exposing identifiers.
6. No force-push, shared-history rewrite, direct protected-default-branch write, or check bypass.

A failed guard blocks only the dependent branch mutation. It must not stop independent branch dispositions, PR repairs, roadmap implementation, tests, or other repositories.

## Gateway enforcement contract

Gateway must resolve this policy before GH-005 authorization validation:

- Verify the authenticated human actor is the configured owner and the target repository owner is exactly the policy owner.
- Resolve the policy version and immutable source digest from protected Gateway configuration; do not trust a caller-supplied policy, owner, scope, or risk acknowledgement.
- Derive the target repository, current default branch/SHA, exact ref/SHA set, and disposition from live reads. Create the internal authorization envelope and child requests automatically.
- Treat `non_atomic_sha_preflight_acknowledged=true` as a policy-level acknowledgement. Do not require a separate batch Issue or user acknowledgement for each repository, batch, or ref.
- Revalidate all live GH-005 guards independently for each child; a changed SHA, active dependency, incomplete inventory, protected ref, or privacy/permission failure rejects only that child.
- Serialize ref mutations for a target repository. After delete, read the exact ref and require authoritative not-found before recording success.
- Audit policy version/digest, actor, target, refs, expected/current SHAs, preflight results, operation IDs, and terminal read-back. Support revocation and stricter repository-local overrides.
- Never ask the user a question to resolve a routine policy, batch, or non-atomic acknowledgement already covered here. If a genuine platform/security guard fails, record the exact blocker and continue all independent work.

## Precedence and revocation

GitHub protections and law/security/privacy constraints take precedence, followed by this owner standing authorization, Gateway's registered operation contract, Bootstrap's portable execution contract, stricter target-local rules, and agent instructions. A target-local rule may be stricter but cannot weaken GitHub protections or expand this policy's owner/repository scope.

The owner may revoke or narrow this authorization by changing the protected Gateway policy and publishing a new version. Revocation prevents new mutations; it does not retroactively alter already completed operations.

## Acceptance tests

- No per-ref or per-batch user confirmation is requested for an in-scope repository.
- The non-atomic limitation is acknowledged once by policy, never repeated.
- Internal authorization records are generated by Gateway and bound to exact live refs/SHAs.
- Changed SHA, active dependency, incomplete inventory, protected/default branch, missing permission, or private-target privacy failure blocks only the affected mutation.
- Unique wanted work is transferred through a reviewed PR; ambiguous content is never silently discarded.
- Unrelated branches and repositories continue after an independent child fails.
- Read-after-delete is required; dispatch/preview alone is not success.
