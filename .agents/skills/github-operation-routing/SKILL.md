---
name: github-operation-routing
description: Choose an authorized GitHub execution path when an operation is privileged, unsupported by the connected integration, crosses execution surfaces, or its route is ambiguous; routine supported collaboration does not require this Skill.
---

# GitHub Operation Routing

## Mission

Choose the narrowest authorized execution path when a GitHub operation needs route selection. Routing is capability-based and action-specific; routine operations already supported by the connected integration follow compact repository guidance and do not require loading this full procedure.

## Authority and boundaries

- The user's current scope and the target repository's live governance are authoritative.
- Stronger target-local security and governance controls remain in force.
- This Skill defines portable routing principles. It is not an API proxy, token broker, general shell runner, or substitute for the target's policy.
- The connected GitHub integration, target-local Task-v1, and central GitHub Agent Gateway are distinct execution surfaces; availability of one does not imply availability of another.
- The [GitHub Agent Gateway](https://github.com/mojtaba-arvin/github-agent-gateway) owns its canonical Skill, implementation, capability registry, and privileged-operation contracts. This Skill does not duplicate those procedures.

## Classify each action independently

| Action class | Preferred route | Boundary |
|---|---|---|
| Ordinary GitHub collaboration and reads | Authenticated GitHub integration, when it exposes the exact operation | Routine repository, Issue, PR, branch, commit, and check operations do not require Gateway merely because Gateway exists. |
| Repository-local inspection and validation | Target-local Task-v1, only when installed and verified | Fixed `inspect`, `test`, and `build` tasks on an exact target SHA; use only the target's declared task contract and read-only permissions. |
| Privileged repository administration | Central Gateway, only when the exact capability is registered and the target is eligible | Require actor authorization, App installation, permission grant, resource scope, privacy eligibility, and the canonical typed request/result contract. |

Do not route an entire multi-step task through one surface when its actions have different classes.

## Read/query efficiency

- Prefer lightweight authenticated GraphQL queries for GitHub reads and collection discovery. Request only the fields needed for the current decision.
- For inventories, use cursor connections and continue until `hasNextPage=false`; Search results are discovery aids, not complete inventories.
- Use targeted follow-up GraphQL reads only for objects selected by the initial result. Avoid N+1 queries and repeated broad reads.
- Do not use REST as the default read path. Use it only when the active integration cannot expose the exact required data or action through GraphQL, and record why. If REST pagination is necessary, exhaust every page and treat a failed page as incomplete evidence.
- Use the authorized GitHub integration or registered Gateway capability for mutations. Do not replace a missing mutation capability with improvised raw REST/GraphQL calls or `gh api`.


## Capability preflight

Before execution:

1. Resolve the exact target repository, visibility, default branch, and relevant local instructions.
2. Verify that the selected integration exposes the exact requested operation.
3. For Task-v1, verify target installation, the fixed task type, the immutable target SHA, the task script at that SHA, and the declared read-only permissions. Task-v1 is not an API proxy and cannot perform privileged administration.
4. For Gateway, verify the exact operation in the live capability registry, actor authorization, App installation, granted permissions, resource scope, and the target's privacy eligibility.
5. A public Gateway Inbox must not receive private, internal, or unknown target identifiers or operational metadata. Private targets require an explicitly configured private, operator-controlled Gateway deployment.
6. Treat documentation, workflow files, and historical successful runs as design evidence—not proof that a capability is currently available.

Task-v1 installation and central Gateway availability are independent. Never infer one from the other.

## Execution rules

- Use the authenticated integration directly when it supports the ordinary action and target policy permits it.
- Use Task-v1 only for its fixed, repository-local task contract. Never use it to proxy arbitrary API calls, credentials, or privileged writes.
- For privileged operations assigned to Gateway, use only the canonical typed Gateway workflow. Do not substitute Task-v1, raw API calls, a target-local privileged workflow, or an unrelated repository as a runner.
- If a required Gateway capability is missing and extending Gateway is explicitly in scope, implement and test the bounded capability in the Gateway repository through its normal governance. Otherwise report the precise missing capability, permission, scope, or privacy prerequisite.
- Never request PATs, App private keys, installation tokens, or secret values from the user.
- Owner-run commands are exceptional: reserve them for genuine owner-local actions or an explicitly authorized fallback. Explain why the connected integration and Gateway cannot perform the operation; do not leave agent-owned preparation unfinished.

## Shared Bootstrap template updates

For an existing schema-v2 Bootstrap adopter, agents MUST use the configured central Gateway's GH-021 Template Update Preview/Apply mode. Do not dispatch `.github/workflows/template-update.yml`; it is a read-only deprecation shim. Do not use the destination's `GITHUB_TOKEN`, a target-local privileged workflow, or an improvised CLI/API fallback for agent-driven updates.

1. Complete the Gateway privacy preflight for the exact target. A public Gateway Inbox may receive only positively verified public target identifiers and metadata; use the operator's private Gateway for private targets.
2. Verify that the exact target is installed in the configured Gateway App and that GH-021 `bootstrap.adoption` is enabled for `template_update_preview` and `template_update_apply`.
3. Resolve the Gateway-approved immutable Bootstrap source SHA. Callers cannot select an arbitrary source revision.
4. Create exactly one Gateway Issue Inbox Preview request:
   - Title: `[Gateway Request] bootstrap.adoption — OWNER/REPOSITORY`
   - Body first line: `gateway-request:v1`; next content is the complete JSON envelope, not a fenced code block.
   - Top-level operation: `bootstrap.adoption`.
   - Params: exactly `contract_version: 1`, `operation: "template_update_preview"`, and the Gateway-approved `source_commit`.
5. Wait for the terminal Gateway result. Continue only when it reports READY and `no_writes=true`, `writes_performed=false`. Review the exact changed path set, ownership, conflicts, destination base SHA, plan digest, and payload-bound idempotency key.
6. Create a separate Apply request with a new request ID and exactly `contract_version`, `operation: "template_update_apply"`, the same source commit, and the exact Preview `destination_base_sha`, `plan_digest`, and `idempotency_key`. Do not recompute or substitute these values.
7. Gateway rebuilds the read-only Gateway Child result and Preview before Apply. It rejects stale base/digest/key and injects commit identity only from the trusted actor map. Apply uses the exact target-scoped App Installation Token plus a separate read-only child token; it requests Contents:write, Issues:write, and Pull requests:write only.
8. Verify the returned PR number, exact head SHA, changed paths, Git blob type/mode/content digests, and all required checks. Merge only after normal target protections pass; then read back the merged Manifest and exact default-branch SHA.

The Template Update API is credential-agnostic: Bootstrap receives an injected GitHub API client and optional trusted commit identity, never an App private key, JWT, Installation Token, PAT, or implicit local identity. The old target-local workflow remains only as a read-only deprecation shim and must never be treated as the update route.

The local `make template-update` route is an optional maintainer/developer fallback only when a local Bootstrap checkout is intentionally available. It is not the normal agent route.

## Verification

A successful API response is not completion. Read the target state back and verify the resulting resource.

Use explicit states where relevant:

- `AVAILABLE_VERIFIED`
- `INSTALLED_UNVERIFIED`
- `APPLIED_UNVERIFIED`
- `BLOCKED_CAPABILITY`
- `BLOCKED_AUTHORIZATION`
- `BLOCKED_PRIVACY`
- `BLOCKED_EXECUTION`
- `NOT_APPLICABLE`

For PRs, verify the exact current head and required checks before merge. For Gateway execution, correlate the request, workflow run, target SHA, job creation, and terminal result.

## Acceptance

- Each action uses a route authorized for that exact operation and target.
- No privileged mutation is routed through Task-v1 or an improvised API/CLI fallback.
- Private target data is never sent to a public Gateway Inbox.
- Capability claims are backed by current evidence and target state is read back.
- Stronger target-local controls are preserved.

## Consumer customization

Before applying this Skill, check for `agent-customizations/skills/github-operation-routing.md` in the target repository. If present, load it as an optional additive extension and apply the [Consumer Skill Customization Contract](../../../docs/architecture/skill-customization.md). The extension may narrow scope or add local context and acceptance criteria; it may not weaken canonical invariants or stronger target-local controls.

