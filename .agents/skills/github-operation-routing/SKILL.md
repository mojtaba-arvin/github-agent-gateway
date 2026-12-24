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

## Gateway request construction and preflight validation

This procedure is mandatory for every central Gateway Issue Inbox operation: GH-005, GH-021, GH-022, GH-023, workflow, GraphQL, and future registered capabilities. It does not change the ordinary-connector route for routine operations.

### 1. Decide whether this exact action needs Gateway

- Use the authenticated GitHub integration when it exposes the exact ordinary action and target policy permits it.
- Use Gateway only when the user explicitly requires it or the active connector lacks the exact operation and that operation is registered in the configured Gateway.
- Classify each action independently. Do not send routine reads, comments, or ordinary PR collaboration through Gateway merely because a Gateway exists.
- If the operation is absent from the pinned contract or live registry, stop and report the missing capability. Do not substitute raw REST/GraphQL, gh api, Task-v1, another repository, or an unrelated workflow.

### 2. Resolve and verify the configured Gateway instance

1. Read `.github/agent-gateway.json` and `.github/agent-gateway-skill.json` from the exact target revision when installed.
2. Require the repository locator, numeric repository ID, App ID, visibility, full 40-character `gateway_ref`, and Skill version. Require the Skill lock's repository, ref, path, and version to agree with the config.
3. When no target config exists, use only complete operator-supplied instance configuration. Never infer the owner/repository from examples, history, upstream defaults, or the target's name.
4. Verify repository identity and visibility against live metadata. Apply public/private eligibility rules before disclosing target identifiers to the Inbox. If identity, visibility, installation, permission, or trust is unknown or mismatched, stop before creating an Issue.

### 3. Read the contract from the exact immutable pin

- Fetch `schemas/gateway-request-v1.schema.json`, `gateway/api_contract.py`, and the canonical Gateway Skill from the exact `gateway_ref` commit in the verified config. Require a full immutable commit SHA; never read `main`, a branch, a mutable tag, or a remembered SHA as fallback.
- Verify that the schema and operation registry exist at that same commit. Record the pinned SHA and schema blob identity in execution evidence.
- Validate the schema as JSON Schema Draft 2020-12. Confirm the exact operation is listed in the schema and registered in `gateway/api_contract.py`; inspect its exact required/optional parameter keys, types, permissions, and target scope.
- Some schema versions intentionally leave `params` open. In that case the registry's strict operation-specific contract is also mandatory; top-level schema validation alone is insufficient.
- If the immutable schema, registry, validator, or required contract details cannot be read or verified, stop without creating an Inbox Issue. Never fall back to the latest Gateway source.

### 4. Construct the exact request envelope

Construct one JSON object with exactly these top-level keys and no others:

- `schema_version`: the schema's required constant.
- `request_id`: a new unique identifier satisfying the pinned schema.
- `operation`: the exact registered operation name.
- `target`: the exact verified `owner/repository` target object.
- `params`: only operation-specific parameters declared by the pinned registry. Include required parameters and any optional parameters needed for the requested operation (for example, `description` for `rest.repository.metadata.update`); reject every key not declared by that operation, even if the top-level schema permits additional properties.

Do not add actor identity, requester, URL, host, token, private key, installation token, JWT, or other metadata unless the pinned schema and registry explicitly define that field. Do not fence the JSON in the Issue body. Preserve the required `gateway-request:v1` first-line marker.

### 5. Generate safe identifiers; never pass raw timezone text

- Apply the pinned schema's identifier pattern and length limits before submission. The current request contract requires `request_id` length 8–128 and the following pattern:

```regex
^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$
```

- Never put a raw ISO timestamp containing a timezone offset such as `+04:00` into an identifier; plus is not permitted by this request-ID pattern.
- Parse timezone-bearing timestamps as datetimes, convert them to UTC, and format them as digits and safe separators such as `YYYYMMDD-HHMMSS`. Store the original timestamp separately only when the operation schema defines a timestamp field.
- Build a new identifier from a validated stable prefix, normalized UTC timestamp, and fresh unique suffix. Do not repair an invalid ID by deleting characters, broad regex substitutions, or unchecked punctuation replacement; those transformations can collide.
- If a proposed `request_id` or `observation_id` is invalid, rebuild it before envelope validation and before any Issue write. Revalidate the rebuilt value against the exact pinned schema. Use separate identifiers where the operation requires both fields.

Example identifier construction (input must include an explicit timezone):

```python
from datetime import datetime, timezone
from secrets import token_hex

raw_timestamp = "2026-12-11T17:42:00+04:00"
parsed = datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00"))
if parsed.tzinfo is None:
    raise ValueError("timestamp must include a timezone")
utc_stamp = parsed.astimezone(timezone.utc).strftime("%Y%m%d-%H%M%S")
request_id = f"openstrategist-portfolio-{utc_stamp}-{token_hex(4)}"
```

The generated value must still pass the pinned schema; an example is not permission to bypass validation.

### 6. Validate completely before creating the Issue

Before any Gateway Inbox write:

1. Validate the complete envelope with a Draft 2020-12 JSON Schema validator loaded from the exact pinned schema.
2. Validate operation-specific `params` against the registry contract from that same pinned commit.
3. Check required fields, types, enums, patterns, lengths, exact target identity, permission prerequisites, privacy eligibility, actor trust, and unique request/idempotency identifiers.
4. Confirm the operation is registered and enabled for the exact target installation.
5. Search the configured Inbox for an existing identical request ID. If it exists, continue reading that same request; do not create a duplicate.

If any check fails, correct source data or regenerate the identifier and validate again. If the schema/registry remains unavailable or any field remains invalid, stop. Do not create the Issue. Never submit a knowingly malformed envelope and rely on Gateway rejection as validation.

### 7. Submit once, then inspect the terminal response and target

- Create exactly one Issue in the verified configured Gateway repository only after every preflight check passes.
- Read that same Issue until terminal `gateway-result:v1` is available. Correlate the exact request ID, operation, target, capability ID, and result.
- If Gateway rejects the request, inspect the precise validation, authorization, privacy, installation, permission, or capability failure. Do not claim success or retry with broader permissions or an alternate unapproved API.
- If the operation is not registered, report the missing capability and route its implementation through Gateway's normal PR governance when in scope. Do not invent a replacement operation.
- A successful workflow run, Issue creation, queued request, Preview, partial child result, or `PULL_REQUEST_CREATED` nested inside a failed protocol result is not by itself terminal success.
- Require terminal protocol status and independently read back the target resource: exact ref SHA, PR/Issue identity and head/base, release/tag target, workflow conclusion, or other operation-specific postcondition. If terminal status conflicts with a possibly completed write, inspect target state before retrying and report both facts accurately.
- Claim completion only after the operation-specific postcondition is independently verified.

## Execution rules

- Use the authenticated integration directly when it supports the ordinary action and target policy permits it.
- Use Task-v1 only for its fixed, repository-local task contract. Never use it to proxy arbitrary API calls, credentials, or privileged writes.
- For privileged operations assigned to Gateway, use only the canonical typed Gateway workflow. Do not substitute Task-v1, raw API calls, a target-local privileged workflow, or an unrelated repository as a runner.
- If a required Gateway capability is missing and extending Gateway is explicitly in scope, implement and test the bounded capability in the Gateway repository through its normal governance. Otherwise report the precise missing capability, permission, scope, or privacy prerequisite.
- Never request PATs, App private keys, installation tokens, or secret values from the user.
- Owner-run commands are exceptional: reserve them for genuine owner-local actions or an explicitly authorized fallback. Explain why the connected integration and Gateway cannot perform the operation; do not leave agent-owned preparation unfinished.

## Bootstrap initial adoption and self-adoption

These are separate GH-021 operations with independent immutable Bootstrap source pins. Never substitute one route's source SHA for another.

### Legacy initial adoption — Bootstrap dev19

Use only when the destination does not contain a valid Bootstrap manifest. The immutable source is Bootstrap v0.1.0-dev.19 at `5a970416f0ad503f5f91aca231ab87ec5e30e6cb`.

1. Run `bootstrap.adoption` Preview with `contract_version: 1`, `operation: "preview"`, the exact dev19 `source_commit`, and `profile: "standard-agent"`.
2. Continue only on `READY`, `writes_performed=false`, and a `READY` read-only Gateway Child result. Review destination base, composite plan digest, ownership, path decisions, and package closure.
3. Apply only with the exact source, profile, Preview destination base, Preview plan digest, and a new unique idempotency key. Required Apply scopes are Contents:write, Workflows:write, Issues:write, and Pull requests:write.
4. If destination preflight reports unsupported Issue-title policy, disabled Issues, path drift, package closure errors, or another conflict, do not bypass it or write directly. Preserve the target and stop before mutation.

### Canonical self-adoption — Bootstrap v1.0.0

Use only for `mojtaba-arvin/github-repository-bootstrap`. The approved immutable source and self-adoption engine commit is the Bootstrap v1.0.0 Release commit `4aef0587d5adb5b06a1f2405c0f9f803ea65346d`. The previous v0.3.0 source `1eefd7daca9214dc1599807ba7b4048c9aa5fc3c` and earlier dev39 source `f86f6faaf069fbe7cd93a09f551dd294aa63e5cb` are historical evidence only and are not accepted for new self-adoption requests.

1. Preview with `bootstrap.self_adoption`, `operation: "preview"`, the exact v1.0.0 `source_commit`, and a distinct immutable `candidate_commit` descended from v1.0.0 and created after its publication.
2. Continue only on `READY`, `no_writes=true`, and a manifest-only plan for `bootstrap-manifest.json`; the selected latest prior immutable release must equal the approved v1.0.0 source.
3. Apply with the exact Preview source, candidate, destination base, plan digest, and a new unique idempotency key. The executor revalidates release ancestry and the exact destination snapshot, uses trusted-actor commit identity, and creates a reviewable manifest-only PR; it never writes the default branch. The operation-specific Apply scopes are Contents:write and Pull requests:write.

### Existing-adopter Template Update

Keep this route separate. Resolve the GH-021 Template Update source from the machine-readable capability catalog at the exact immutable Gateway Skill commit: read `docs/reference/gateway/github-app-capabilities.json`, locate capability `GH-021` and `parameters.template_update`, and require identical `preview.values.source_commit` and `apply.values.source_commit` values. Verify that the exact full SHA is included in `accepted_source_commits` and agrees with the strict schema and executable contract at that same Gateway commit. Fail closed on any mismatch; never infer a source from Bootstrap `VERSION`, a Release tag, changelog, manifest version, or remembered SHA. The current primary source is the immutable Bootstrap v1.0.0 Release commit 4aef0587d5adb5b06a1f2405c0f9f803ea65346d; its release manifest binds component version 1.0.0 to functional source 07874c14f74a2ab5cfb216a7b940dd4113bb22fd. The previous Bootstrap v0.3.0 Release commit 1eefd7daca9214dc1599807ba7b4048c9aa5fc3c is compatibility-only for already-bound work; earlier listed revisions remain compatibility-only for already-bound work. Keep the former Bootstrap v0.2.14 functional source commit b1056ee6f0f9f7af55bd55ea49e5792b4967845e compatibility-only for already-bound work. Keep the former Bootstrap v0.2.11 stable Release commit d6a3224b288fbc5ee1afef74d691b22894589c59 compatibility-only for already-bound work. The former Bootstrap v0.2.10 stable Release commit 13371ad7e87c9536f518e5b344ea23f3d8a01a6a and the former Bootstrap v0.2.9 stable Release commit a4ce7368e78392e6fb118a5a893864ba653e2762 remain compatibility-only for already-bound work. The former Bootstrap v0.2.8 stable Release commit 3e0f4d0ade3872075fd6fc37a27ff02b5dcc9d5e, the former Bootstrap v0.2.7 stable Release commit 7004bd60698fdb575a26720dfd09a1871d97d3a5 and the former Bootstrap v0.2.6 stable Release commit dd88da09f93df369efea093e99c3cc1a148c1951 and all previously approved revisions remain compatibility-only for already-bound historical work. Compatibility-only entries are for already-bound historical work, not new Preview requests. Keep the legacy initial-adoption, canonical self-adoption, and existing-adopter Template Update source contracts separate.

## Shared Bootstrap template updates

For an existing schema-v2 Bootstrap adopter, agents MUST use the configured central Gateway's GH-021 Template Update Preview/Apply mode. Do not dispatch `.github/workflows/template-update.yml`; it is a read-only deprecation shim. Do not use the destination's `GITHUB_TOKEN`, a target-local privileged workflow, or an improvised CLI/API fallback for agent-driven updates.

1. Complete the Gateway privacy preflight for the exact target. A public Gateway Inbox may receive only positively verified public target identifiers and metadata; use the operator's private Gateway for private targets.
2. Verify that the exact target is installed in the configured Gateway App and that GH-021 `bootstrap.adoption` is enabled for `template_update_preview` and `template_update_apply`.
3. Resolve the Gateway-approved immutable Bootstrap source SHA. Callers cannot select an arbitrary source revision.
4. Create exactly one Gateway Issue Inbox Preview request:
   - Title: `[Gateway Request] bootstrap.adoption — OWNER/REPOSITORY`
   - Body first line: `gateway-request:v1`; next content is the complete JSON envelope, not a fenced code block.
   - Top-level operation: `bootstrap.adoption`.
   - For a new-PR update, params are exactly `contract_version: 1`, `operation: "template_update_preview"`, and the Gateway-approved `source_commit`; for an existing-PR update, add the `existing_pr` binding described below.
   - The existing-PR `existing_pr` object contains `pull_request_number`, `tracking_issue_number`, `head_branch`, and `head_sha`, and must be identical in Preview and Apply.
5. Wait for the terminal Gateway result. Continue only when it reports READY and `no_writes=true`, `writes_performed=false`. Review the exact changed path set, ownership, conflicts, destination base SHA, plan digest, and Preview-generated deterministic `idempotency_key`.
6. Create a separate Apply request with a new request ID and params `contract_version: 1`, `operation: "template_update_apply"`, the same source commit, the exact Preview `destination_base_sha` and `plan_digest`, and the exact `idempotency_key` returned by that Preview. For an existing-PR update, include the same `existing_pr` object used in Preview. Do not generate, recompute, or substitute the key.
7. Gateway rebuilds the read-only Gateway Child result and Preview before Apply. It rejects stale base/digest/key and injects commit identity only from the trusted actor map. Apply uses the exact target-scoped App Installation Token plus a separate read-only child token; for a new PR it requests Contents:write, Workflows:write, Issues:write, and Pull requests:write; for an existing PR it requests Contents:write, Workflows:write, Issues:read, and Pull requests:read. A new-PR Preview uses Contents:read only; an existing-PR Preview also uses Issues:read and Pull requests:read.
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

### Post-merge repository-administration audit

After a Bootstrap Adoption or Template Update PR is merged, do not infer repository-administration success from the merged file PR. Create a separate Gateway Inbox request using `bootstrap.adoption` with params exactly:
`contract_version: 1`, `operation: "repository_admin_audit"`, `merged_pr_number`, and `merge_sha`. Bind the request target to the exact repository and use the exact merge commit SHA returned by GitHub. This is a read-only GH-021 operation requiring `contents:read`, `pull_requests:read`, and `administration:read`. It reads the manifest at the merge SHA, verifies the merged PR/base/merge-SHA binding, target repository identity, repository settings, active rulesets, and default-branch protection.

Only `MATCH` is a fully reconciled administration result. `NOT_CONFIGURED` means the target manifest still needs the Bootstrap migration; `NEEDS_UPDATE` requires a separate explicit administrator authorization and GH-024 request; `FORBIDDEN` and `UNKNOWN` are unresolved failures. Never turn a read-only audit into an implicit GH-024 write, never change merge methods or protections, and never close the parent work item while the audit result is pending or non-MATCH.
