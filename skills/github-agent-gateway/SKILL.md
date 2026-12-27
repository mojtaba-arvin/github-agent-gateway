---
name: github-agent-gateway
description: Install, upgrade, audit, repair, and verify the read-only Gateway task baseline in an explicitly named target repository. Route privileged repository operations through the central Gateway API, qualify immutable source revisions, and verify PR/CI and live capability evidence. Also invoked as the required Gateway child Skill by GitHub Repository Bootstrap.
---

# GitHub Agent Gateway

## Mission and boundaries

Own the complete Gateway lifecycle for one explicitly named target repository: discover current state, qualify a reviewed immutable Gateway source revision, prepare target-local files through normal PR governance, run safe acceptance tests, and report verified operational capability. When invoked by Bootstrap in child mode, return the qualified file plan to the parent instead of opening or merging a separate PR.

This skill is independently invocable. It is also a required child skill of `github-repository-bootstrap`; Bootstrap delegates all Gateway-specific source, installation, upgrade, and operational verification work here rather than maintaining a second implementation.

Canonical source: `skills/github-agent-gateway/SKILL.md` in the exact Gateway repository configured by the consumer. This Skill and the complete Gateway-owned target installation bundle are versioned and tested together. Consumers do not copy this Skill into their repositories; `.github/agent-gateway-skill.json` pins its source path, immutable commit SHA, and version. The configured repository is resolved through `.github/agent-gateway.json`; never infer it or silently default to the upstream repository.

## Issue title policy

For human-authored Issues in the Gateway repository, follow the canonical [Issue title policy](../../docs/contributing/issue-title-policy.md): `type(scope): lowercase action-oriented summary`. Its validator and `Issue title policy` workflow enforce the syntax prospectively. The machine-generated `[Gateway Request]` and `[Gateway Protocol]` prefixes are reserved transport exceptions; preserve their exact producer formats and never alter request-body schemas or routing semantics to satisfy the human title grammar. Do not mass-rename historical Issues.

## Modes

- **INSTALL**: add the standard read-only task-v1 Gateway baseline to a target that does not have it.
- **BOOTSTRAP_CHILD**: qualify and plan only Gateway-owned artifacts as a child of `github-repository-bootstrap`; return exact file contents, modes, ownership, digests, config, lock, and the complete AGENTS routing block for the parent's combined Preview/PR. Never return paths owned by Bootstrap. This mode is read-only and must not create an Issue, branch, commit, PR, workflow run, or merge.
- **UPGRADE**: update an existing installation to a newly reviewed immutable Gateway commit.
- **AUDIT/REPAIR**: inspect drift, preserve local/project-owned state, and repair only the Gateway-owned paths through a PR.
- **CAPABILITY OPT-IN**: use an explicitly requested central Gateway API operation with its registered permission and resource scope. Never install a target-local privileged workflow or infer opt-in from an unrelated Gateway installation.

The current user request is the scope authority. Work only on the named target repository. Never broaden to a portfolio unless explicitly requested.

## Orphaned workflow run removal — GH-002

The high-risk `workflow.run.delete_orphaned` operation is a last-resort cleanup path for a platform-orphaned Actions run. It is not a general run-history cleanup API and must never be replaced with generic `rest.request`.

Use it only when all of the following are independently verified for the exact run:
- The run is still `queued`, has no conclusion, and its repository, event, head branch, and full head SHA match the request.
- Its exact source pull request is closed and unmerged, and the PR head repository, branch, and SHA match the run.
- The source head branch ref is absent from the repository.
- The exact run has zero assigned jobs.

The executor repeats run, PR, branch-ref, and job checks immediately before DELETE, then requires a subsequent exact-run GET to return 404. Any mismatch, existing branch, active/assigned job, open or merged PR, or non-queued run fails closed without deletion. The operation requires Actions:write, Pull requests:read, and Contents:read. Do not delete default-branch runs or runs whose source PR/branch identity cannot be established.

## Gateway instance discovery contract

The operator, not the target repository, selects the Gateway instance. When Gateway setup is not yet present in the target, obtain the explicit operator configuration defined by `schemas/gateway-instance-config-v1.schema.json`; do not ask the target to discover Gateway from its own files. Require the selected owner/name locator, numeric repository ID, numeric operator-owned App ID, full immutable commit SHA, expected visibility, and Skill version. Resolve the repository by ID and compare live metadata. Verify the commit and Skill version independently, then verify the exact target repository identity, target visibility, App installation, and required App permissions. When operating through the central Inbox, use GH-022 `gateway.instance.qualify` for this live check; it returns a structured `GATEWAY_*` result and stops before any subsequent operation if qualification fails. Missing evidence returns a stable `GATEWAY_*` status and stops before target metadata is submitted to an Inbox. The null values in `examples/gateway-operator-config.json` are placeholders only; they are not defaults. See [Gateway Instance Discovery](../../docs/agent/protocol/gateway-instance-discovery.md) for the status/remediation contract.

## Bootstrap child invocation contract

When the caller is `github-repository-bootstrap`, the parent has already established the target, pinned Bootstrap source SHA, target governance, and combined adoption transaction. Enter `BOOTSTRAP_CHILD` mode. Resolve the Gateway repository/ref only from the parent's pinned `.github/agent-gateway.json` and `.github/agent-gateway-skill.json`; validate the exact SHA and `VERSION` and run Gateway source qualification. Use only `bootstrap_child_files` from `templates/target-installation-manifest.json`: `.github/agent-gateway.json`, `.github/agent-gateway-skill.json`, and `.github/agent-capabilities.md`. The latter is the canonical source for the complete routing contract. The consumer's root AGENTS.md receives only a concise mandatory pointer to this document and the immutable Gateway lock/config; never duplicate the full routing block there. Do not return `.github/agent-policy.json`, `.github/workflows/agent-task.yml`, or `.github/agent-tasks/*`; these are Bootstrap-owned and supplied by the parent's pinned manifest. Return exact contents, modes, SHA-256 digests, generated lock/config metadata, and the routing block. Mark every Gateway-owned consumer path `externally-managed`. Do not create a second tracking Issue, branch, commit, PR, or workflow run, and do not merge. The parent owns the one Preview, one issue-linked PR, and final read-back for the combined transaction. If a Gateway path conflicts, report it to the parent so the combined Preview is BLOCKED; never partially install Gateway outside the parent transaction.

The child Skill markdown is never copied into the target. The target receives only the Gateway-owned locator, Skill lock, and capability documentation; Bootstrap-owned policy, workflow, and task scripts come from Bootstrap's own manifest. App installation, permissions, credentials, Actions enablement, and actor trust remain operator-side and are never provisioned by this mode.

The child request must conform to `schemas/bootstrap-child-request-v1.schema.json`; it carries the exact target repository name/ID, explicit operator `instance_config`, and the minimum `contents:read` permission only. The child result must conform to `schemas/bootstrap-child-v1.schema.json`. After assembling the three manifest-defined Gateway files, run the exact pinned Gateway checkout's `python -m gateway.instance_cli --bootstrap-child-request-json <request.json> --bootstrap-child-files-json <files.json>` with the protected token-mint environment. The request's target repository ID is checked against live GitHub metadata before installation-scope verification. Return the resulting JSON unchanged. The CLI recomputes per-file digests, the aggregate file-manifest digest, and the qualification attestation; do not hand-author or downgrade the contract. Preserve `BOOTSTRAP_CHILD_ATTESTATION_INVALID` and `BOOTSTRAP_CHILD_FILES_INVALID` with their `error.stage` and safe message; never convert them into a successful empty child plan. The parent must independently validate both schemas, recompute every digest, and verify source files at the attested commit before combining plans.

## Mandatory routing decision

The **Required operation routing** procedure is maintained in `.github/agent-capabilities.md` and is the canonical installed consumer contract. Root `AGENTS.md` contains only a concise mandatory pointer to that document and the immutable Gateway lock/config.

- If the user explicitly requests Gateway for an operation, invoke this skill and use the configured Gateway when the exact operation is registered and the target passes the Gateway privacy and authorization preflight. Do not silently substitute a direct connector call, raw API request, or owner CLI command merely because one is available.

- **A missing direct Connector action is not a stop condition for a registered privileged operation.** Classify the requested operation semantically before checking the Connector's action inventory. For branch/ref deletion, repository metadata, rulesets, milestones, Environment lifecycle, workflow dispatch, and other privileged catalog operations, check the configured Gateway first. If the Connector lacks the equivalent direct mutation but Gateway registers it, submit through the Gateway Issue Inbox; do not conclude the task is impossible, invent a tool name, or switch to raw API/CLI.
- Resolve the consumer's exact Gateway locator from `.github/agent-gateway.json` (`gateway_repository`). Never infer it from the target owner or use the upstream author's repository by default. If unset, stop before any Inbox write and ask for the exact operator-configured `OWNER/REPOSITORY`.
- After installation, the consumer's root `AGENTS.md` must contain a concise, mandatory pointer to `.github/agent-capabilities.md`, `.github/agent-gateway.json`, and `.github/agent-gateway-skill.json`, including the requirement to read the full routing contract before consequential operations. The full routing block remains in `.github/agent-capabilities.md`; do not duplicate it in `AGENTS.md`.
- For privileged repository administration (for example branch/ref deletion, repository metadata or template flags, rulesets, milestones, Environment lifecycle, and workflow dispatch), inspect the live Gateway capability catalog and exact operation registry before choosing a mutation path. When the exact operation is registered and the target is eligible, prefer the central Gateway Issue Inbox so its App identity, minimum-permission token, request correlation, and audit/read-back path are used.
- Keep routine Issue/PR collaboration, ordinary repository reads, and repository-local inspect/test/build execution on the connected GitHub integration or target-local task-v1 as appropriate. Do not route every GitHub action through Gateway.
- If the exact operation is not registered, state the precise missing capability. When the user has asked to extend Gateway and the change is within scope, implement and test the bounded capability instead of silently bypassing Gateway. Use a direct connector only when the user explicitly authorizes that fallback or Gateway is ineligible and the operation is not being required to pass through Gateway.
- Public Gateway Inbox requests are allowed only for a target independently verified as public. Never send private/internal/unknown target identifiers or metadata to a public Gateway; use an authorized direct integration or the operator's private Gateway fork.
- Never route privileged mutations through task-v1. Its allowlist remains exactly `inspect`, `test`, and `build`, with `contents: read` only.


## Non-negotiable safety

- Never push directly to the target default branch, force-push, bypass branch protection, add bypass actors, or weaken required checks.
- Resolve the actual default branch and exact current HEAD before planning or writing.
- Use an issue-linked feature branch and a normal PR. Keep all existing stronger controls.
- Gateway/task-v1 jobs remain read-only: exactly `contents: read`, no secrets, PATs, App private keys, installation tokens, production credentials, or write-capable task credentials.
- Do not use this repository's privileged Actions, or any other repository, as a runner relay for target task execution. Target execution runs only in the target repository's Actions.
- Never install target-local privileged repository-operation workflows or policies. Use the central Gateway Issue Inbox and require explicit user intent for each operation.
- Do not claim a feature is operational from a file, successful API write, queued run, historical run, or source README. Verify exact merged SHA, exact workflow run, terminal conclusion, and read-back.
- Never ask the user to paste a token, private key, or secret into chat. Do not retrieve secret values.
- Preserve project-owned files and target-local customizations. For managed paths, inspect diffs and use three-way reconciliation; fail closed on conflicts.

### Credential custody invariant — mandatory for every target

- The Gateway App private key (`GATEWAY_APP_PRIVATE_KEY`) is configured and consumed only in the operator's Gateway repository as a repository Actions secret; `GATEWAY_APP_ID` is a Gateway-repository Actions variable. Neither credential is ever configured in a target repository or instruction library. The central Issue Inbox uses the Gateway repository's protected workflow and actor/permission policy; it does not require an Environment approval gate unless the specific workflow explicitly declares one. The separate maintainer-only personal Projects provisioner has its own Environment contract.
- Never ask the user to paste the key into chat, terminal output, an Issue/comment, or a PR. Never retrieve or print secret values.
- The App JWT is created only inside the Gateway workflow. Use the official pinned `actions/create-github-app-token` action to mint a short-lived installation token scoped to one explicitly authorized repository and the minimum operation-specific permissions. Do not invent an Environment approval requirement for workflows that do not declare one.
- The Gateway consumes that installation token inside its own workflow. Never forward the key, JWT, or installation token to the target repository, target Actions, task-v1, agent-controlled code, artifacts, logs, or request payloads.
- Target task-v1 remains independent: it receives only its own read-only `GITHUB_TOKEN` and never needs the Gateway App identity.
- Do not confuse the Gateway App's installation grant with the connected GitHub integration's user authorization. Inspect the actual installed permissions and test the exact operation; documentation that an API supports App tokens does not prove that this installation has the required permission.

## Phase 1 — Discover target and installed state

1. Confirm exact `OWNER/REPO` from the request; do not infer a target from the current connected repository.
2. Read target root `AGENTS.md`, `.github/agent-capabilities.md`, `.github/agent-capability-status.md`, `.github/agent-gateway.json`, `.github/agent-gateway-skill.json`, bootstrap manifest, and relevant workflows/policies when present. For an existing installation, classify the Skill lock as MATCH, MISSING, MODIFIED, CONFLICT, or NOT_APPLICABLE. A missing lock is expected for first-time INSTALL; use only the already-loaded immutable qualified Skill source and an explicitly selected Gateway repository to create it.
3. Resolve default branch and exact HEAD. Inspect PRs, open branches, current CI/check contexts, Actions enabled state, Issues availability, and target governance.
4. Inventory Gateway-owned paths and classify each as MATCH, MISSING, MODIFIED, CONFLICT, or NOT_APPLICABLE. Do not overwrite an unknown file merely because its name matches a conventional path.
5. Distinguish:
   - connector-direct API operations (e.g. creating Issues, applying/removing an existing label);
   - task-v1 repository execution;
   - central Gateway API operations with operation-specific permissions and resource scope.
   These are separate capabilities and credentials.

## Phase 2 — Qualify the canonical Gateway source

1. Read the Gateway README, `VERSION`, canonical Skill, architecture, security/operations docs, target setup guide, relevant schemas, validators, templates, tests, and release notes at one candidate commit.
2. Resolve and pin a full 40-character lowercase commit SHA. Never pin `main`, a branch, or a floating tag in a target workflow/policy.
3. Confirm parser, schema, policy example, workflow template, validator source pin, tests, and docs agree at that exact Gateway commit.
4. Qualify the standard generic inspect/test/build scripts, capability template, and consumer Skill-lock template under this repository's `templates/` directory. They are Gateway-owned distribution assets and are covered by this repository's manifest and regression tests. Confirm the lock version equals `VERSION` at the candidate commit.
5. For central API operations, verify the registered operation, required permissions, resource scope, adversarial tests, and live evidence in the capability catalog. Do not install a target-local operation template or policy.
6. Inspect current source commit and CI evidence. Do not trust a previously reviewed SHA or README claim without reading current implementation.
7. If source components disagree, tests are missing, permissions are broader than documented, or the candidate commit is not fully qualified, stop with `GATEWAY_SOURCE_NOT_QUALIFIED`. Do not pin or install it.

The Gateway's task-v1 contract is limited to `inspect`, `test`, and `build`. The target task job receives `contents: read` only and invokes a fixed target-owned script. Requests cannot supply commands, paths, URLs, refs other than the exact commit field, or credentials.

## Consumer Skill source lock

The consumer lock is `.github/agent-gateway-skill.json`. It is metadata, not a copied Skill. Its `source.repository_config`, `source.repository_field`, and `source.ref_field` identify the Gateway repository and source pin (`.github/agent-gateway.json#gateway_repository` and `.github/agent-gateway.json#gateway_ref`); `source.path` identifies the canonical Skill; `source.ref` is a full immutable commit SHA; and `version` must equal the Gateway `VERSION` file at that same commit.

The lock's `source.ref` and `.github/agent-gateway.json` `gateway_ref` must always be identical. `.github/agent-policy.json` remains Bootstrap/shared policy and does not carry a Gateway source pin. The Skill, standard installation bundle, tests, and `VERSION` are one release unit. A Skill-only update still advances both pins to the reviewed Gateway commit; if any managed template changed, reconcile it in the same target PR.

### INSTALL lock creation

1. Copy `templates/target-agent-skill.json` to `.github/agent-gateway-skill.json`.
2. Replace its source-ref placeholder with the exact qualified 40-character Gateway commit SHA and set `version` to that commit's `VERSION`.
3. Set `source.ref` to exactly the same SHA written to `.github/agent-gateway.json` `gateway_ref`.
4. Keep the configured repository reference pointed at `.github/agent-gateway.json#gateway_repository`; do not duplicate an owner/name value or default it to the upstream repository.
5. Add a compact root `AGENTS.md` instruction to read this lock and load the canonical Skill at the exact configured repository/ref/path before Gateway lifecycle work. Preserve unrelated instructions. The canonical installed routing document in `.github/agent-capabilities.md` contains the same rule.

### Existing-consumer migration (lock not yet installed)

Consumers installed before the Skill lock was introduced will not have `.github/agent-gateway-skill.json`. During an explicit UPGRADE, migrate them in the same PR; do not require a separate reinstall:

1. Resolve the Gateway repository only from `.github/agent-gateway.json` `gateway_repository`. If it is null, invalid, inaccessible, or not the intended instance, stop with `SKILL_SOURCE_UNCONFIGURED`; never infer the upstream repository.
2. Resolve the legacy source SHA from `.github/agent-policy.json` `gateway_ref` only for the one-time legacy migration; then write it into `.github/agent-gateway.json` `gateway_ref`. Require a full 40-character lowercase SHA; placeholders, branch names, tags, or missing values fail closed with `SKILL_PIN_MISMATCH`.
3. At that exact repository and SHA, verify that `skills/github-agent-gateway/SKILL.md` and `VERSION` exist and can be read. Read the legacy version there. This verified policy pin becomes the three-way reconciliation base.
4. Compare the legacy source with the newer qualified candidate using the normal UPGRADE procedure. Create `.github/agent-gateway-skill.json` with the legacy or candidate values as appropriate, and update it to the candidate SHA/version in the same consumer PR. Never write a guessed or floating ref.
5. If the legacy source cannot be read or qualified, stop without modifying the consumer. Report the exact source or pin failure.

### UPGRADE procedure
1. Read `.github/agent-gateway.json` and `.github/agent-policy.json`. Resolve the exact configured `OWNER/REPOSITORY`; if it is null, invalid, inaccessible, or not the intended Gateway instance, stop with `SKILL_SOURCE_UNCONFIGURED` or the precise source error. If `.github/agent-gateway-skill.json` is missing, follow the existing-consumer migration procedure above and derive the old pin from `.github/agent-gateway.json` `gateway_ref`. If absent, use `.github/agent-policy.json` `gateway_ref` only as the one-time legacy fallback, and migrate it into the Gateway config in the same PR. Never fall back to the public upstream.
2. Verify the current lock is structurally valid and that its source SHA equals `.github/agent-gateway.json` `gateway_ref`. Resolve the candidate Gateway default-branch HEAD to a full commit SHA. A branch name is used only for discovery; never write a branch or tag into the consumer lock.
3. Inspect the complete diff from the installed source SHA to the candidate. Confirm the candidate is merged on the configured Gateway's default branch, its exact-head CI is green, the manifest and tests qualify, and its Skill, templates, policy, workflow, and docs agree at that exact commit.
4. Read `VERSION` at both commits. Require a strictly newer SemVer version at the candidate. If the SHA changed but the version did not increase, or if the candidate is a downgrade, stop with `SKILL_VERSION_NOT_ADVANCED`; do not infer a release from commit date or branch movement. If the candidate SHA and version already match, report `UP_TO_DATE` without creating a PR.
5. Reconcile every Gateway-owned path in `templates/target-installation-manifest.json` against the candidate. Preserve consumer-owned state and stronger controls. Use a three-way comparison against the installed source; classify each path as MATCH, MISSING, MODIFIED, or CONFLICT. Never blindly overwrite a modified file. Resolve safe non-conflicting changes and stop for an actual conflict.
6. In one issue-linked target feature branch and normal PR, update all changed Gateway-managed files, `.github/agent-gateway.json` `gateway_ref`, `.github/agent-gateway-skill.json` `source.ref` and `version`, and the installed capability-status source SHA when present. Keep the two SHA pins identical. Do not add a target-local privileged workflow, updater workflow, token, or secret.
7. Run target-local validation and CI on the exact PR head. Merge only through normal target governance. Re-read the merged files and verify both pins, version, and managed-file parity against the exact candidate Gateway commit.
8. After merge, load the newly pinned Skill. Report the source repository, old/new versions and SHAs, PR/merge SHA, exact-head checks, preserved local changes, and any remaining operational acceptance gap.

### AUDIT behavior

AUDIT is read-only. Validate the lock shape, configured source, immutable SHA, source availability, source version, equality with `.github/agent-gateway.json` `gateway_ref`, and managed-file parity. Report one of `SKILL_LOCK_MISSING`, `SKILL_SOURCE_UNCONFIGURED`, `SKILL_PIN_MISMATCH`, `SKILL_VERSION_DRIFT`, `SKILL_SOURCE_UNAVAILABLE`, `MANAGED_FILE_DRIFT`, `CONFLICT`, or `UP_TO_DATE`. Do not create branches, update files, or open PRs during AUDIT. REPAIR/UPGRADE writes only after explicit user intent and uses the normal PR process.

No scheduled cross-repository writer is installed. Consumers request UPGRADE when they want to adopt a reviewed release; this avoids distributing a write-capable updater or broad token to every target.

## Phase 3 — Install or upgrade standard task-v1

For every standard installation, use the same canonical profile; do not vary actor model, permissions, task types, workflow, or generic scripts by project language.

1. Copy `.github/agent-policy.example.json` (or its byte-identical `templates/target-agent-policy.json` mirror), `templates/target-agent-task.yml`, `.github/agent-capabilities.md`, `templates/target-agent-gateway.json`, `templates/target-agent-skill.json`, and all three `templates/agent-tasks/*.sh` files byte-for-byte from the qualified immutable Gateway source. Verify the template manifest and Gateway-local regression tests before installation; apply only the documented generated-field substitutions to the Skill lock.
2. Set `.github/agent-gateway.json` `gateway_ref` to the exact qualified source SHA and use the authenticated owner's numeric GitHub actor ID. Do not accept actor identity from request bodies.
3. Keep the task allowlist exactly `inspect`, `test`, and `build`; the task job has `contents: read` only.
4. Add/update root `AGENTS.md` with a short, mandatory pointer to `.github/agent-capabilities.md`, `.github/agent-gateway.json`, and `.github/agent-gateway-skill.json`; require agents to read the canonical capability document before consequential operations. Keep the complete routing section only in `.github/agent-capabilities.md`. Preserve unrelated instructions and validate target-specific character limits.

5. Set `.github/agent-gateway.json` `gateway_repository` to the exact operator-selected Gateway fork. The template is intentionally `null`; never default it to the upstream repository or infer it from the target owner. If the operator has not identified the Gateway instance, leave it null, report that Gateway Inbox routing is not yet configured, and request the exact `OWNER/REPOSITORY` before any privileged Inbox write.
6. Update `.github/agent-capabilities.md` and `.github/agent-capability-status.md` with the exact installed SHA and separately classified observed states. Ensure `.github/agent-gateway-skill.json` `source.ref` equals `.github/agent-gateway.json` `gateway_ref` and its `version` matches `VERSION` at that source SHA. Do not claim `AVAILABLE_VERIFIED` before the smoke test.
7. Use the target repository's issue-linked branch naming and commit conventions. Open a PR containing only intended Gateway-owned changes plus necessary capability documentation.
8. Validate exact template blob parity against the pinned source; run target-local tests and CI on the exact PR head.
9. Merge only after required checks pass and normal protection permits it. Re-read the merged default-branch files and exact SHA.

For an upgrade, compare the pinned old source and candidate source, show the full relevant diff, preserve target-owned changes, and upgrade through a normal PR. Never synchronize by blind overwrite.

## Phase 4 — Central Gateway API capabilities

### Request construction and validation — mandatory

Before creating a Gateway Inbox Issue, read the exact immutable, qualified Gateway revision's `schemas/gateway-request-v1.schema.json` and the matching `gateway/api_contract.py` operation registry. Do not construct a request from memory, a floating `main` branch, an old example, or a previous request. The JSON Schema defines the public envelope and operation-specific parameter shapes; the Python registry/parser is the executable enforcement contract.

1. Parse and validate the complete `gateway-request:v1` envelope and JSON first, including `schema_version`, `request_id`, operation, target shape, and parameter object.
2. Validate every operation-specific parameter against that operation's exact schema and registry entry before target authorization, duplicate admission, Preview, Apply, or token creation. Unknown and missing parameters fail closed.
3. Keep identifier contracts separate:
   - `request_id` follows the top-level schema's request-correlation pattern.
   - `observation_id` is an operation parameter, not an envelope field. For GH-023 `rest.installation.repositories.list`, it must match `^[A-Za-z0-9._:-]{1,128}$` (1-128 ASCII letters/digits/dot/underscore/colon/hyphen).
   - `idempotency_key` is required only by the operations that declare it and follows that operation's own contract.
   Never transfer a pattern from one identifier to another or relax an unrelated identifier to accommodate a timestamp.
4. Do not place an ISO-8601 timestamp directly into an identifier. A UTC offset's `+` is not valid in the GH-023 `observation_id`. Keep timestamps in a dedicated timestamp field when the operation defines one; otherwise use a stable safe identifier, for example `openstrategist-portfolio-20261211-1742` or `run_2026.12.11-1742`.
5. Only after envelope and operation validation succeeds may the workflow check target visibility and trusted actor authorization, reject duplicate request IDs/idempotency keys, and proceed to the relevant Preview/Apply path. The Apply workflow must independently re-fetch and validate the exact request digest and operation parameters before any operation-scoped App token is minted or executor is called.
6. Treat a rejected validation as terminal for that submitted Issue. Read its structured `gateway-preview:v1` result fields (`stage`, `field`, `code`, and `message`), correct the source data, and submit a fresh request with a fresh request ID. Do not infer success from Issue creation, workflow dispatch, or queue admission.
7. For operations with a Preview/Apply contract, inspect the terminal Preview result and proceed only when it explicitly authorizes the exact plan and reports no writes. Submit Apply with the exact Preview-bound values and then wait for the terminal Apply result and target read-back. For other registered operations, wait for the terminal operation result and its documented read-after-write verification.

For GH-023, the following are valid `observation_id` examples: `openstrategist-portfolio-20261211-1742`, `run_2026.12.11-1742`. Values containing `+`, spaces, or an empty string are invalid. The rejection must identify `params.observation_id` and `INVALID_IDENTIFIER_FORMAT`; never treat it as an undifferentiated request failure.

Privileged repository API operations are executed through the central Gateway Issue Inbox using the registered `gateway-request:v1` contract. They do not install a target-local workflow, parser, policy, or secret. The operation registry and capability catalog are the source of truth; never route these requests through the repository-local read-only task runner.

### Public Inbox privacy boundary — mandatory

Before creating a Gateway request, verify the target repository visibility. The public Gateway Issue Inbox is **not eligible for private target repositories**. A privacy scrub after submission is not an acceptable protection boundary.

- If the target is private, do not place its owner/repository name, branch/ref, Issue/PR numbers, SHAs, metadata, or operation payload in an Issue/comment on the public Gateway repository.
- Stop with `PRIVATE_GATEWAY_REQUIRED` unless an explicitly configured private Gateway deployment and private request inbox are available.
- Use only that private Gateway's own protected workflow and App installation. Never copy App keys or installation tokens into any target repository or instruction library.
- For public targets, continue only after verifying that the exact operation is active in the public Gateway's live capability catalog.


- **GH-001 — workflow dispatch:** `workflow.dispatch` requires Actions:write on the exact target installation, a registered workflow allowlist, typed inputs, and exact run correlation. `params.ref` must be a safe bare branch or tag name; GitHub does not accept a raw commit SHA or fully qualified `refs/heads/...` path. Gateway resolves the named ref to its immutable SHA and correlates the exact run against that SHA. A successful dispatch response is not a successful target workflow.
- **GH-005 — guarded branch deletion:** `rest.refs.delete` requires Contents:write, Administration:read, Pull requests:read, Issues:read, and Actions:read. Issues:read verifies linked Issue work; Actions:read inventories active workflow runs. Both are mandatory fail-closed lifecycle preflight checks. Supply the exact expected SHA for the branch and `expected_default_branch_sha` for the default branch. The request must include `ref` under `heads/`, `expected_sha`, `expected_default_branch_sha`, `lifecycle_disposition` (`DELETE` or `DISCARD`), minimum-length `lifecycle_evidence`, and `confirm_no_linked_issue_work: true`. The evidence string must repeat the exact branch name (without `heads/`) and the full expected branch SHA; use `Exact target ref heads/<branch> at expected SHA <40-character-sha>.` The validator's error reports the missing exact values. If the branch's useful changes were replayed into a different merged PR (for example a squash replacement), supply `replacement_pr_number` and name that exact `PR #N` in the evidence. For an open replacement PR, additionally supply its exact `replacement_pr_branch` and `replacement_pr_head_sha`, and include the PR number, branch, and full head SHA in lifecycle_evidence. Gateway verifies that the PR remains open, targets this repository's default branch, and every branch-specific changed path has the same type, mode, and blob SHA on the old branch and exact replacement head; it rechecks the exact PR head immediately before deletion. The result reports `transferred_to_open_pr` separately from `preserved_on_default_branch`; an open transfer is not a merge. These confirmation booleans are evidence-backed executor attestations after the required live scans; they are not prompts to ask the user to repeat an already-granted branch-lifecycle authorization.

  **Standing authorization and agent decision:** When the user has authorized roadmap/branch-lifecycle execution and deletion of branches whose useful changes are already integrated, recoverable from an immutable source/PR, or demonstrably obsolete, the agent must make the merge/reconcile/delete decision from repository evidence. Do not ask for per-branch approval or repeat the non-atomic SHA-race acknowledgement. Scope that authority to the exact repository and reviewed refs.

  **Large batch route:** For a reviewed set of terminal refs in one public target repository, use the dedicated [single-run GH-005 batch workflow](../../docs/reference/gateway/branch-cleanup-batch.md), not N child `rest.refs.delete` Issues. One closed, digest-pinned `gateway-authorization:v1` Issue covers 1–100 refs in one public repository owned by the Gateway owner and sets `non_atomic_sha_preflight_acknowledged: true` once; one owner-authored Gateway `workflow.dispatch` request starts one workflow run and injects the exact source Issue and trusted actor identity. Shared inventories are read once, exact refs are revalidated, merged-PR proofs and mutations use GraphQL chunks of 10, and every ref receives its own postflight outcome. The public Gateway Inbox rejects private targets before minting the target App token; private identifiers and payloads require a private Gateway inbox. A partial batch is not atomic and must never be blindly replayed. Use the single-ref path when an open replacement PR transfer proof is required or work must be scheduled independently.

  The agent chooses `DELETE` when no unique useful content remains. Choose `lifecycle_disposition=DISCARD` only when unique paths are not needed and the evidence supports retiring that content. `confirm_unique_content_discard=true` is mandatory whenever unique paths would be lost, even under owner standing authorization; it records an evidence-based agent decision, not a request for another user confirmation. Never infer disposability from age, inactivity, or merge state alone. If useful unique content remains and is not recoverable, preserve it or convert it into a normal PR; do not discard it. For `DISCARD`, the result enumerates discarded paths. For a branch superseded by a separate merged replacement PR, provide `replacement_pr_number` to prove exact changed-path content preservation. For a branch transferred to an open replacement PR, use the single-ref path and provide `replacement_pr_number`, `replacement_pr_branch`, and `replacement_pr_head_sha`; require exact per-path blob equality and pre-delete head revalidation, and do not claim the content is merged to the default branch. For unique tree content not proven preserved, `DELETE` requires the paired optional `archive_tag` and `expected_archive_tag_sha` proof. Never combine DISCARD with archive proof.

  The Gateway rejects the default/protected branch, active ruleset matches, open PR references, linked Issue work, and active workflows, then verifies ref absence. Unique branch changes are compared only at changed paths using bounded, nonrecursive Git-tree lookups (maximum 200 tree reads; each nonrecursive tree response is capped at 8 MB, while all other API responses and recursive tree reads retain the 1 MB cap). Active workflow checks query only queued/in-progress/waiting/pending/requested runs with 20 records per page; missing, malformed, or truncated inventories fail closed. GitHub's delete-ref endpoint has no atomic compare-and-delete; the SHA checks are preconditions, not an atomic server-side guard. A single batch acknowledgement covers only its exact pinned refs/default SHA. A changed SHA, ambiguous evidence, or failed precondition stops that ref and requires fresh review; batch approval cannot be extended to new refs or repositories.
- **GH-006 — repository label definitions:** `rest.labels.list/create/update/delete` uses Issues:read/write on the exact target repository. Distinguish creating a repository label definition from applying/removing an existing Issue/PR label.
- **GH-007 — Git tag lifecycle:** `rest.tags.create` creates an annotated tag object and ref at the exact requested commit SHA, refuses existing-tag replacement, and reads the result back. For tag names beginning with `v`, the target token additionally requests Administration:write alongside Contents:write so an existing RepositoryRole:admin tag-creation rule can authorize the App without adding a bypass actor or changing the ruleset. Ordinary non-`v` tags retain Contents:write only. If the target installation lacks the required scope or GitHub rejects the operation, stop; never add a bypass actor or weaken tag protection.
- **GH-012 — repository metadata:** description, complete Topics list, and boolean `is_template` get/update; the template flag is live E2E verified. Use the central Gateway's fixed operation and its App permission boundary. Do not install a target-local metadata workflow or copy App credentials.
- **GH-014 — Governance:** repository-level rulesets only; Administration:write; never imply arbitrary repository settings or Organization/Enterprise governance.
- **GH-017 — Milestones:** repository-scoped milestone list/create/update/delete; closing is an update with `state: "closed"`; deletion is refused while open Issues remain assigned and must verify absence.
- **GH-018 — Projects v2:** Organization-owned Projects only. Requires Organization Projects read/write approved for the exact Organization plus the relevant repository read permission. Personal user-owned Projects are not covered by GH-018. If no Organization installation/grant is available, mark live acceptance pending rather than substituting a PAT or a personal Project.

For every operation, verify the target owner/repository, actor allowlist, installed permission, exact request ID, terminal result, and read-back. Missing permission or out-of-scope owner fails closed; never broaden a token to make a request pass.

### Projects v2 scope and provisioning

Projects v2 has two distinct ownership models. Never treat them as interchangeable, and never describe the personal provisioner as GH-018.

#### GH-018 — Organization-owned Projects v2

GH-018 is the general Gateway API capability for **Organization-owned Projects v2 only**. It uses the central Gateway Issue Inbox and the registered GraphQL operations:

- `graphql.projects.list` and `graphql.projects.fields` for discovery and field metadata.
- `graphql.projects.add_item` and `graphql.projects.remove_item` for Issue/PR membership.
- `graphql.projects.update_field` for supported typed values.

Before using GH-018, verify that the exact target is an Organization, the Gateway App is installed/authorized for that Organization, Organization Projects:read/write is granted, and the relevant repository read permission is present. Adding an Issue or PR requires the corresponding read permission. Personal user-owned Projects are out of scope. If no Organization installation/grant is available, mark live acceptance pending; do not substitute a personal PAT or a personal Project as evidence.

#### Maintainer-only Personal Projects v2 provisioner

The separate personal-account provisioner is a narrow upstream-maintainer exception, not GH-018 and not a general fork capability. It is intentionally restricted to `mojtaba-arvin/github-repository-bootstrap`, Gateway Issue #109, and the trusted numeric actor ID enforced by the protected Gateway workflow. Use it only when the user explicitly requests a personal user-owned Project and the request matches that allowlist.

1. Read the maintainer-only [Personal Projects v2 provisioner guide](https://github.com/mojtaba-arvin/github-agent-gateway/blob/main/docs/maintainers/projects-v2.md) and inspect the active workflow at the same Gateway revision. The private instruction library is an agent instruction source only, never a runtime dependency.
2. Confirm requested Issues are open, belong to the allowlisted target repository, and are not pull requests. Reject duplicates, invalid numbers, unknown fields, stale digests, replay, and title collisions.
3. Ensure credentials are already configured in the Gateway protected `github-admin` Environment. Never ask for credential values in chat or copy credentials into any target repository or instruction library.
4. Post the exact `gateway-project-v2-remote:v1` request from the maintainer guide as a comment on Gateway Issue #109. Do not post it to the target repository.
5. Inspect and approve the pending `github-admin` Environment deployment only after confirming the repository, title, request ID, and Issue numbers.
6. Wait for terminal workflow success and read back the Project URL, privacy, linked Issue numbers, Priority and Workstream options, and sanitized completion audit comment.
7. Never claim operational until the real Project URL, all requested Issue items, configured fields, and read-back are verified.

The personal provisioner uses a classic PAT with **only** the `project` scope because the verified App installation did not have personal Projects permission. Store `GATEWAY_PROJECTS_TOKEN` only in the Gateway repository's protected `github-admin` Environment. Expose it only to the single protected Apply step that performs the fixed Projects GraphQL operations. Preview, ordinary task-v1, pull-request code, target workflows, and agents receive neither the PAT nor the App installation token. Missing credentials fail closed.

The Gateway App private key remains only as a repository Actions secret in the Gateway repository. The Gateway creates its App JWT and one-repository installation token internally; it does not forward either to the target. For an Organization-owned Project, use an App installation token only when Organization Projects permission is explicitly granted and the exact operation passes a real test. Never broaden either path by accepting arbitrary repository names or actor IDs from the request body.

### GH-019 — repository Environment lifecycle

GH-019 exposes only `rest.environments.list`, `rest.environments.get`, and `rest.environments.delete`. It does not create or update Environments. These operations are repository-scoped and must target the exact repository included in the Gateway App installation.

- `rest.environments.list` and `rest.environments.get` require **Actions: read**. They expose Environment metadata and visible protection configuration only; never read, return, log, or infer Environment secret or variable values.
- `rest.environments.delete` is destructive and requires **Actions: read**, **Administration: write**, **Deployments: read**, and **Contents: read**. Disclose the Administration: write grant and the destructive effect before proceeding.
- Before deletion, inspect the exact Environment and bind the request to its current `updated_at` and `config_sha256`. Both values must match the inspected state at Apply time.
- Require both explicit confirmations: `confirm_delete_protection_rules: true` and `confirm_delete_environment_secrets: true`. These acknowledge that deletion removes the Environment, its protection rules and deployment-branch restrictions, and all Environment secrets/variables. Secret plaintext is never retrieved or returned.
- The Gateway independently scans the target default branch's `.github/workflows/` and `templates/` paths. Refuse deletion if the Environment name is referenced, if the scan is incomplete, or if any Deployment records remain for that Environment.
- After deletion, verify that the Environment GET returns **404**. A successful DELETE response alone is not acceptance.
- Never delete an Environment that still protects an active deployment or approval gate. Migrate and verify the replacement security boundary first; fail closed on stale configuration, incomplete scans, remaining Deployments, missing permissions, or failed absence read-back.

### App-backed repository metadata operations

These operations execute inside the Gateway through the central `gateway-request:v1` Issue Inbox, separate from task-v1. The Gateway App private key is held only as a repository Actions secret in the Gateway repository; the target receives no App private key, JWT, or installation token. Never copy secret references into a target-local workflow.

GH-012 exposes only the typed repository metadata fields documented in the live capability catalog. It is not a generic admin/API proxy. The current supported update fields are Description, the complete Topics list, and the boolean `is_template` flag. The template flag is implemented and live E2E verified; consult the capability catalog for the current evidence and supported field contract.

- GitHub App permissions are high-impact: `Administration: write` for repository metadata updates, with the required metadata read boundary, installed only on explicitly selected repositories. Disclose that Administration: write is broader than these fields.
- Never expose the key, JWT, or installation token to the agent, task jobs, repository files, logs, artifacts, or target repositories.
- Use fixed schemas and endpoints; reject unknown fields, malformed values, oversized payloads, untrusted actors, stale digests, replay, and unauthorized repositories.
- Preview binds the exact repository, requested fields, request ID, authenticated event/actor, policy version, and before-state into the request digest. Apply re-fetches and revalidates the request and state before minting the one-repository, minimum-permission token.
- Preserve omitted fields. Read back every requested field and publish a sanitized audit result; do not report success from a successful HTTP write alone.
- Do not impose an independent Environment reviewer as a blanket precondition for Issue Inbox GH-012. Follow the exact current workflow and capability contract: the current Issue Inbox Apply workflow does not declare a protected Environment. Separate workflows such as one-time template seeding or release publication may have their own explicit Environment gates; do not conflate them with GH-012.
- If the trusted actor, public-target privacy check, App installation, permission grant, request validation, or read-back is not verified, fail closed and report the exact blocker.

### GH-008 — one-command tag-to-Release publication

For a normal repository release where the target repository already has a trusted tag-triggered distribution workflow, prefer `rest.releases.publish_from_workflow`. One Gateway Issue request supplies the exact target commit SHA, immutable tag name, annotated tag message, release notes containing the matching committed changelog heading, exact workflow file path, and expected artifact name. The idempotency key is derived by Gateway from those fields; callers do not calculate it.

The operation reads release markers from the exact immutable tag commit. By default, `version_file` is the root `VERSION`, `changelog_file` is the root `CHANGELOG.md`, `tag_prefix` is `v`, and `tag_suffix` is empty. Consumers with independent product version namespaces may override `version_file`, `changelog_file`, `tag_prefix`, and `tag_suffix`; for example, an SDK may use `callrecorder-sdk/VERSION`, `callrecorder-sdk/CHANGELOG.md`, and `tag_prefix=sdk-v`. When `version_code_file` is supplied, Gateway validates its positive Android versionCode and derives the default `-code.<N>` suffix (an explicit suffix must match). The final tag must exactly equal the configured prefix, version marker, and suffix, and the exact changelog heading must occur once at that commit. Do not assume every product uses a root VERSION/CHANGELOG.md pair or a v-prefixed tag.

The operation uses the GitHub App to create the annotated tag only when absent, or verifies an existing tag points to the exact requested commit. It then waits for the exact active workflow, tag ref, and source SHA to complete successfully. If the push event did not start a run, it dispatches the same workflow with the exact tag and request correlation. It inventories the single named artifact, rejects symlinks, unsafe/duplicate filenames, oversized or ambiguous bundles, computes SHA-256 for every file, and delegates to the guarded GH-008 draft/resume/upload/read-back/publish transaction.

After `workflow_dispatch`, the returned `workflow_run_id` is the only run ID used for read-back. Retry bounded GETs for 404 or incomplete metadata; never repeat the dispatch mutation during read-back. Missing identity fields are eventual-consistency gaps, while conflicting non-empty identity fields fail closed. If the accepted tag/ref/dispatch sequence ends as `RESULT_UNCONFIRMED`, reconcile that exact three-write sequence by reading the annotated tag, exact workflow run, named artifact, published Release, and SHA-256 asset digests. A verified publication resolves to `published` with `retry_authorized=false`; it does not authorize a new dispatch or tag write. The safe-retry diagnosis remains separate and applies only when no dispatch mutation was accepted and exact tag/ref preconditions prove retry is safe.

One request therefore covers tag creation, distribution build, artifact verification, all Release assets, and final publication. No separate tag Issue, workflow-dispatch Issue, or per-asset Issues are needed. Reuse the same Issue and request identity for a safe retry; do not mint a new key or tag. The minimum target App permissions for `rest.releases.publish_from_workflow` are Actions:write and Contents:write; Administration:write is not required. The distinct `rest.releases.publish_bundle` path requires Actions:read and Contents:write. Do not bypass tag protection. Use `rest.releases.publish_bundle` only when a successful artifact and explicit digest manifest are already available and the caller intentionally wants to skip tag/build orchestration.
### GH-008 — one-request target Release bundle publication

For a target repository release with multiple downloadable files, prefer the single registered `rest.releases.publish_bundle` operation over separate create/upload/publish requests. One Gateway Issue request carries the exact immutable tag and peeled commit SHA, release notes containing the exact versioned changelog heading, one successful target workflow run and artifact name, a bounded asset manifest (name, content type, relative artifact path, SHA-256), and the deterministic `release-bundle-v1:` idempotency key.

The tag must exactly equal the configured `tag_prefix` + version marker + `tag_suffix`. By default, `version_file` is the root `VERSION`, `changelog_file` is the root `CHANGELOG.md`, `tag_prefix` is `v`, and `tag_suffix` is empty. Consumers with independent product version namespaces may override `version_file`, optional `version_code_file`, `changelog_file`, `tag_prefix`, and `tag_suffix`. For example, an SDK may use `callrecorder-sdk/VERSION`, `callrecorder-sdk/CHANGELOG.md`, and `tag_prefix=sdk-v`. If `version_code_file` is supplied, Gateway validates its positive Android versionCode and derives the default `-code.<N>` suffix (an explicit suffix must match). Gateway reads all markers at the exact immutable tag commit and requires exactly one matching changelog heading. Do not assume every product uses a v-prefixed tag or root VERSION/CHANGELOG.md.

The operation verifies the workflow run belongs to the exact target repository and commit, downloads the artifact once, validates every path and digest, creates or safely resumes only a metadata-identical draft Release, uploads all declared assets, checks every remote digest and the exact asset inventory, then publishes and reads back the Release and immutable tag target. A failed operation leaves a resumable draft and a typed failure; it must never publish an incomplete bundle, overwrite a conflicting asset, or create a duplicate Release. Replays with the same idempotency key are rejected at admission or return a verified already-published result through a permitted recovery path. The minimum target App permissions for `rest.releases.publish_bundle` are Actions:read and Contents:write; Administration:write is not required. Keep the existing granular GH-008 operations for narrow maintenance, but do not use them for a normal multi-asset release.

The default contract is deliberately strict: the successful workflow run's `head_sha` must equal the immutable release tag's peeled `target_sha`. Keep that behavior for ordinary same-commit releases. Do not remove or weaken the equality check.

An opt-in `workflow_binding` is available only when the workflow definition must execute from the protected default branch while the artifact is explicitly built from a different immutable source tag. The binding object contains exactly:
- `sha`: full workflow-definition commit SHA recorded as the run's `head_sha`;
- `path`: exact workflow file path recorded by GitHub for the run;
- `provenance`: a declared JSON asset name, expected `schemaVersion`, and safe dotted field paths for source SHA, workflow run ID, and release tag;
- `manifest`: a distinct declared JSON asset name, expected `schemaVersion`, and safe dotted field paths for source SHA, workflow run ID, release tag, repository, version, and versionCode.

When `workflow_binding` is present, Gateway requires a successful `workflow_dispatch` run from the live protected default branch, exact `head_sha == workflow_binding.sha`, exact workflow path, and proof that the workflow SHA remains reachable from the live protected default branch. The binding's provenance and manifest assets must both be declared in the asset manifest with `application/json` content types and valid SHA-256 digests. Gateway parses the exact downloaded bytes and independently verifies that both documents bind the exact immutable `target_sha`, artifact workflow run ID, and tag name; the manifest must additionally match the exact target repository, version marker, and `version_code_file` value. The versionCode marker file is mandatory in this mode. Missing, malformed, unsafe, mismatched, expired, or tampered evidence fails closed before draft creation or asset upload.

The complete `workflow_binding` object is part of the deterministic `release-bundle-v1:` idempotency key. A caller-supplied source SHA alone is never provenance. The source tag still must resolve to the exact `target_sha`; the workflow SHA and source SHA remain distinct, independently verified identities. Do not use GH-003 generic REST, direct connectors, or a new tag to work around a same-SHA mismatch.
### Python/PyPI release capability

The release adapter uses the strict `agent-release:v1` request marker and is a separate explicit opt-in; it is not part of standard task-v1 and is not implied by Gateway installation.

- Support only the fixed `python-pypi` profile. Derive package/version/tag from trusted repository files; reject dynamic versions and unsupported release layouts.
- Require exact source SHA, stable SemVer, matching changelog heading, non-empty `uv.lock` with `uv lock --check`, canonical existing OIDC/Trusted Publishing tag-push publisher, and release-evidence verifier.
- Verify the exact protected-default-branch PR gate and exact-source qualification workflow; confirm the target package/version is absent from PyPI and the candidate is not a downgrade.
- Require protected `release-approval` Environment, independent required reviewer, Prevent self-review, default-branch-only deployment policy, and a separate single-repository Release App with only Contents:write plus Metadata:read.
- The Release App credential and sentinel exist only in the protected Environment and become available only after approval. The App creates only the exact annotated tag; the existing publisher performs publication.
- Never add a bypass actor, weaken tag rules, move/delete an existing tag, run interactive `make release` through task-v1, or expose release credentials to agent-controlled code.
- Verify exact tag target, publish workflow run, PyPI package/version, and GitHub Release by read-back. Report `RELEASE_NOT_IMPLEMENTED`, `BLOCKED_NO_INDEPENDENT_APPROVER`, `BLOCKED_TAG_PROTECTION`, `PUBLISHED`, or the exact failure state honestly.

## Phase 5 — Acceptance and operational verification

After merge:

1. Verify the exact immutable Gateway SHA in target policy/workflow and confirm every managed file matches its source blob.
2. Verify Actions and Issues are enabled. If Actions are disabled, keep canonical files installed but report `TARGET_ACTIONS_NOT_ENABLED`; never use a different runner.
3. Submit one harmless `inspect` task against an exact reviewed target commit SHA that contains the installed script.
4. Locate the exact Actions run created by that Issue/comment. Verify validation and execution jobs, request ID, task type, checked-out SHA, terminal conclusion, and expected output.
5. For GH-006 repository label creation, submit a harmless uniquely named smoke-test label only when the user explicitly authorizes creating it. Verify the central Gateway Apply result and target API read-back. Do not install a local label workflow.
6. Keep these states distinct:
   - `GATEWAY_SOURCE_QUALIFIED`
   - `GATEWAY_REF_PINNED`
   - `SKILL_LOCK_VALID`
   - `SKILL_SOURCE_VERSION_PINNED`
   - `TARGET_POLICY_PRESENT`
   - `TARGET_WORKFLOW_PRESENT`
   - `TARGET_TASK_SCRIPTS_PRESENT`
   - `TARGET_ACTIONS_ENABLED`
   - `TARGET_WORKFLOW_RUN`
   - `END_TO_END_VERIFIED`
   - optional operation-specific installed/verified states.
7. A workflow file or successful dispatch is not a successful execution. A successful task run does not prove optional operations. Each capability needs its own evidence.

## Phase 6 — Reporting

Return a concise but complete report:

- Target repository, default branch, exact pre/post HEAD.
- Mode: INSTALL, UPGRADE, AUDIT/REPAIR, or CAPABILITY OPT-IN.
- Canonical Gateway source SHA and qualification evidence.
- PR URL, merge commit SHA, changed paths, and exact-head CI result.
- Task-v1 policy, workflow, scripts, actor ID policy, and permission read-back.
- Exact smoke-test workflow run ID/URL, request ID, checked-out SHA, terminal conclusion, and output verification.
- Central API operations used and verified independently, with exact permissions, resource scope, and read-back.
- Remaining blockers and precise state: `PREPARED_NOT_APPLIED`, `APPLIED_UNVERIFIED`, `AVAILABLE_VERIFIED`, or `BLOCKED`.

Never report a target as Gateway-ready unless its exact merged files, Actions availability, and harmless end-to-end run are verified.


### GH-022 — Gateway instance qualification

- **Operation:** `gateway.instance.qualify` over the central Gateway Protocol v1 Inbox.
- **Use:** qualify the exact operator-selected Gateway repository, immutable commit, canonical Skill version, target repository identity/visibility, App installation identity, and operation-specific minimum permissions before a parent Bootstrap flow consumes Gateway-owned files or performs a later operation.
- **Parameters:** the complete non-secret `instance_config` from `schemas/gateway-instance-config-v1.schema.json` plus an explicit `required_permissions` map. Never put tokens, private keys, installation IDs, or credentials in the request.
- **Execution:** Gateway reads its own pinned source using the workflow token, including `VERSION`, the canonical Skill, machine-readable `docs/reference/gateway/github-app-capabilities.json` catalog, and `.github/agent-capabilities.md` routing document at the same immutable commit. It verifies the target using the short-lived App token already minted for that exact repository. It checks the App ID and installation ID outputs from the protected token-mint action and calls `/installation/repositories` with the installation token so a token for another repository cannot qualify the target. Never call JWT-only `GET /installation` with an installation token.
- **Attestation:** success includes canonical SHA-256 digests for the Skill, machine-readable Capability Catalog, and routing document, exact Gateway/target IDs, App/Installation IDs, and the granted permission subset. Verify the digest over canonical JSON and independently verify all source digests against the pinned Gateway commit. The digest is an integrity checksum, not a detached signature; use the trusted Gateway workflow run and its exact `head_sha` as provenance.
- **Result:** `GATEWAY_INSTANCE_QUALIFIED` on complete success; otherwise preserve the exact `GATEWAY_*` status and stage. Treat every failure as a stop condition.
- **Safety:** GET-only; no Issue, branch, ref, commit, PR, workflow run, or merge is created by the operation. Existing public-Inbox visibility preflight remains authoritative; a public Gateway does not qualify private, internal, or unknown targets.
- **Boundary:** GH-022 qualifies Gateway and App identity; it does not authorize or execute a later privileged mutation. The versioned `BOOTSTRAP_CHILD` v1 result contains exactly the three Gateway-owned files from the installation manifest, each with mode/content/SHA-256, plus a digest of the sorted file manifest. It is plan-only. Bootstrap validates this child contract, merges it with Bootstrap-owned files, and alone owns the combined Preview, conflict decision, PR, and merge. The parent still applies its own policy and obtains explicit intent for high-impact operations.


## Bootstrap initial adoption for repositories without a manifest (GH-021)

For a destination that does not yet have a valid schema-v2 `bootstrap-manifest.json`, use the Gateway `bootstrap.adoption` initial-adoption mode. Resolve the source from the GH-021 capability catalog and cross-check the strict request schema and executable contract before submitting a request.

- New Preview requests must use immutable Bootstrap v1.0.13 release commit `876d8c1164c120be2a3c0fba8c6c67045ab32bc2`, whose release manifest registers Gateway child v0.4.0 at `1adf15e1a814099b07c9430b4a83ce0162de8e26`; this remains distinct from existing-adopter Template Update source `75fb12ba67215479cb8a706900b64f2b5318c1fc` (Bootstrap v1.1.0). The previous v1.0.12 release commit `052716a23467266e4e081dc3482a72f58100dde3`, v1.0.8 release commit `ff348abf385b83321c51c683806499839613e701`, v0.2.19 and earlier approved release commits remain compatibility-only for already-bound Apply requests.
- Preview is read-only and accepts only `contract_version=1`, `operation=preview`, the exact source SHA, and `profile=standard-agent`. It must return `READY`, the exact destination base SHA, and the composite plan digest before any Apply.
- New Apply requests use the same Bootstrap v1.0.13 release SHA and must bind the exact READY Preview `destination_base_sha`, `plan_digest`, and unique `idempotency_key`. The previous Bootstrap v1.0.12 release commit `052716a23467266e4e081dc3482a72f58100dde3` and v1.0.8 release commit `ff348abf385b83321c51c683806499839613e701` remain accepted only for already-bound Apply requests. The prior v0.2.19, v0.2.18, v0.2.17 and v0.2.16 release commits and legacy v0.1.0-dev.19 source commit are accepted only for already-bound Apply requests with those exact bindings. Apply is PR-only; never write the default branch or replay a stale plan.
- The legacy Bootstrap v0.1.0-dev.19 commit `5a970416f0ad503f5f91aca231ab87ec5e30e6cb` is compatibility-only for an already-bound Apply. It is rejected for every new Preview and may be supplied to Apply only with the exact prior READY Preview base SHA, digest, and idempotency key. Do not use the legacy pin to create a new adoption plan.
- Preserve destination-owned paths and fail closed on conflicts, missing source closure, or unverified child evidence. Apply only after a fresh Preview is READY and all conflicts are resolved.

## Bootstrap adoption: composite schema-v2 updates (GH-021)

For an existing repository with a schema-v2 bootstrap-manifest.json, route adoption through the Gateway bootstrap.adoption capability and the pinned Bootstrap composite Template Update contract. Do not dispatch the legacy template-update.yml workflow or call an initial-adoption path for an existing adopter.

1. Resolve the GH-021 Template Update source dynamically from the capability catalog at this exact immutable Gateway Skill commit. Read `docs/reference/gateway/github-app-capabilities.json`, locate capability `GH-021`, then `parameters.template_update`. Use the identical `preview.values.source_commit` and `apply.values.source_commit` as the sole primary source for new requests, and verify that this exact full 40-character lowercase SHA is present in `accepted_source_commits`. Cross-check the corresponding strict enums/defaults in `schemas/gateway-request-v1.schema.json` and the executable source pin in `gateway/api_contract.py`; any disagreement is `GATEWAY_SOURCE_NOT_QUALIFIED` and must stop before Preview. Do not infer the source from Bootstrap `VERSION`, a release tag, a changelog, a manifest version, or a remembered SHA. The primary source is the immutable Bootstrap 1.1.5 release commit b1fe300e15876651e47d5302eb70f2abca2c988c; its release manifest pins component version 1.1.5 to functional source commit 8d2d61883782b08f3e6011856df5f5b8c05d4405 and Gateway child version 0.4.0 at 1adf15e1a814099b07c9430b4a83ce0162de8e26. Keep the previous Bootstrap 1.1.4 release commit b4832535dfa02725f0585025fc3cc428d3c0d104 compatibility-only. Keep the previous Bootstrap 1.0.15 release commit 9e297a267ea102606bc31cdea201d23c57e8c0a8 and Bootstrap 1.0.14 release commit 20bbb2863a341c8cf78095afef59fff6f3b9f6b7 compatibility-only for already-bound work. Keep the previous Bootstrap v1.0.8 release commit ff348abf385b83321c51c683806499839613e701 compatibility-only for already-bound work. Keep the previous Bootstrap 1.0.6 release commit 8b6f06de5f2eff53c1d1ed139a394e072af20885 compatibility-only, followed by the previous Bootstrap 1.0.5 release commit 7851d6633de8749b8567cd02bcc12e2fa36025fd. Keep the previous Bootstrap 1.0.4 release commit 92b040156a49e87f9dce5b8cb03bfb64d4ae9659 compatibility-only. Keep the previous Bootstrap 1.0.3 release commit 6cfed00429b8ee662978b7f9fe3f1369268173db compatibility-only. Keep the previous Bootstrap 1.0.0 release commit 4aef0587d5adb5b06a1f2405c0f9f803ea65346d compatibility-only. The previous Bootstrap v0.3.0 release commit 1eefd7daca9214dc1599807ba7b4048c9aa5fc3c remains compatibility-only for already-bound work. Keep the previous Bootstrap 0.2.26 release commit 6dba46f05c1137346650f5a624454d1c5b3a14c7 compatibility-only. Keep the previous Bootstrap 0.2.25 release commit 5ee42534d48b3a4ce0ded5daf30e669754735dee compatibility-only. Keep the previous Bootstrap 0.2.23 release commit 41b015994c617fd1921d79c96daf1fc04fef08c6 compatibility-only. Keep the previous Bootstrap 0.2.20 release commit c8778886fda3d490cb95e9d02bfe25fad79b6031 compatibility-only. Keep the previous Bootstrap v0.2.19 release commit f15d9003f51495a3998a972b7306a77f71852492 compatibility-only, and keep the prior Bootstrap v0.2.18 release commit 1b409e11345615b2a363d42bc8df2fd6697b01ea, v0.2.17 release commit 55603992cf3fcc220fe5971596797dc6523fb47f compatibility-only, and v0.2.16 release commit 9c9ee1d4e5d7c2e9502c37b5c2a2d93808f3cc4e compatibility-only for already-bound work. Keep the prior Bootstrap v0.2.15 release commit ce6a95f57bb04c658e725558e0dcfad3318d522d compatibility-only for already-bound work, and keep functional source snapshot 069145619687583c7f3bf0143cf6dc9c0007e9d5 compatibility-only for already-bound work. Keep the former Bootstrap v0.2.14 functional source commit b1056ee6f0f9f7af55bd55ea49e5792b4967845e compatibility-only for already-bound work. Keep the former Bootstrap v0.2.11 release commit d6a3224b288fbc5ee1afef74d691b22894589c59 compatibility-only for already-bound work. Keep the former Bootstrap v0.2.10 release commit 13371ad7e87c9536f518e5b344ea23f3d8a01a6a and the former Bootstrap v0.2.9 release commit a4ce7368e78392e6fb118a5a893864ba653e2762 compatibility-only for already-bound work. Keep the former Bootstrap v0.2.8 release commit 3e0f4d0ade3872075fd6fc37a27ff02b5dcc9d5e, the former Bootstrap v0.2.7 stable-release commit 7004bd60698fdb575a26720dfd09a1871d97d3a5 and the former Bootstrap v0.2.6 release commit dd88da09f93df369efea093e99c3cc1a148c1951 and Bootstrap v0.2.5 release commit 31d246ebba12330a221ae92edbd27c2a1fa2e53d, Bootstrap v0.2.4 release commit 76f2b3281fd198b71b26c7bc55b3d3bd3490c86a, and the Bootstrap v0.2.2 functional source snapshot e395d8b0fc1d78371b4bf6d27788b05575667fe0 and the earlier Bootstrap v0.2.1 source snapshot e6bae7a2be0bb20ce78536e1da6869564685a3db as compatibility-only for already-bound work; previous Bootstrap v0.2.1 source revisions d353cfce18f9e16836dd86541a3119de4c73392a and 8d648c91cca290e0b238747093491fce6d87f764 as compatibility-only entries for already-bound work; earlier Bootstrap v0.2.0 and RC5 revisions remain compatibility-only entries for previously bound work. Use compatibility-only entries solely for already-bound work: a Preview using one must include the exact existing_pr binding (PR number, tracking Issue, head branch, and head SHA); an Apply using one must carry the exact prior Preview destination_base_sha, plan_digest, and idempotency_key. A Preview without existing_pr is new work and must use the catalog's primary source. Preview uses contract_version=1 and operation=template_update_preview, is read-only, and requires `contents:read`. When `existing_pr` is supplied, it additionally requires `issues:read`, `pull_requests:read`, and `administration:read` so it can inspect the exact PR/Issue binding, repository merge methods, and active base-branch rulesets. It must return the real composite plan, exact `destination_base_sha`, `plan_digest`, and `idempotency_key`; NOT_RUN, missing child evidence, incomplete governance data, or any target write is a hard failure.
2. Review the exact destination base SHA, plan digest, changed paths, per-file source/destination hashes, ownership classifications, merge-base evidence, and preserved destination paths. Verify that repository-owned, owner-managed, and externally-managed paths are not overwritten by Bootstrap. Treat MANAGED_PATH_DRIFT, path collisions, missing source files, hash mismatches, and semantic conflicts as blockers; repair the owning source or ownership contract and run a fresh Preview. For existing-PR updates, inspect the target repository's enabled merge methods and every active ruleset matching the base branch. If the base is already an ancestor of the PR head, the update commit must have only the exact original PR head as parent. If rebase-only/linear-history constraints make a required two-parent update incompatible, fail Preview with a typed no-write conflict.
3. Apply with contract_version=1, operation=template_update_apply, and the same exact primary source SHA resolved and cross-checked from the pinned capability catalog during Preview. Bind the exact Preview `destination_base_sha`, `plan_digest`, and `idempotency_key`. If an `existing_pr` binding is supplied, use its exact PR number, tracking Issue, head branch, and head SHA; update that same PR only. Existing-PR Apply requires `contents:write`, `workflows:write`, `issues:read`, `pull_requests:read`, and `administration:read`. Otherwise Apply creates one issue-linked PR with its separate minimum permission set. Apply is PR-only; never write directly to the default branch, force-update refs, bypass required checks, or reuse a digest after the destination base changes. After an existing-PR branch update, perform bounded read-only reconciliation of the exact branch ref, PR, linked Issue, commit marker, parent list, destination base, and planned tree. Return success only when every expected value matches; otherwise return PARTIAL with expected-versus-observed evidence. Never replay Apply to repair read-back.
4. After the adoption PR is merged through normal repository policy, read back the final default-branch SHA, Manifest provenance/verification state, all managed-file hashes, and preserved ownership counts. Record VERIFIED only when the independent read-back proves every required hash and ownership invariant.

5. After the content PR is merged, run a separate read-only post-merge administration audit against the same target. Use `bootstrap.adoption` with `contract_version=1`, `operation=repository_admin_audit`, the exact `merged_pr_number`, and the exact `merge_sha`. The request target must be the same repository. This mode requires `contents:read`, `pull_requests:read`, and `administration:read`; it verifies the merged PR/base/merge SHA, target manifest identity, desired administration contract, repository settings, active rulesets, and default-branch protection. It returns `MATCH`, `NEEDS_UPDATE`, `NOT_CONFIGURED`, `FORBIDDEN`, or `UNKNOWN` with the target ID, request ID, merge SHA, observed/desired values, and timestamp. `MATCH` is the only fully reconciled administrative state. `NOT_CONFIGURED` requires the manifest migration; `NEEDS_UPDATE` requires a separate explicitly authorized GH-024 request; `FORBIDDEN` and `UNKNOWN` are not success. The audit is GET-only: it never invokes GH-024, writes the manifest, changes settings, alters merge methods, or edits rulesets/branch protection. Never report the file PR as fully complete while the audit remains pending or non-MATCH.

\n\n6. Persist the terminal audit in the target manifest through the separate `repository_admin_record` mode. Pin `source_commit=087fc8e3bea86e2cd3605fe4f1205b13b335b54d` and provide the exact merged PR number/SHA, current target default-branch SHA, audit Issue number, audit request ID, audit idempotency key, and a deterministic `repository-admin-record-v1:` idempotency key bound to target + merge SHA + audit key + request ID. This mode requires target `contents:write`, `pull_requests:write`, `administration:read` and a separate Gateway control token with `issues:read`. It retrieves the unique terminal GH-021 result, re-reads repository settings, active rulesets, default-branch protection, and manifest blob SHA, and rejects any mismatch or stale base. Existing-PR lookup is filtered to the exact deterministic head branch and bounded page size; it must not enumerate all target PRs. It uses Bootstrap's pure `repository_admin_evidence.py` recorder and creates/reuses a deterministic manifest-only branch and normal PR. It never changes repository settings or protections and never writes the default branch. A terminal `NOT_CONFIGURED` result is recorded as legacy evidence with `desired=null`; it is not represented as a settings match. Merge each evidence PR through normal repository policy, then rebuild the Fleet report from the recorded manifests.

The Gateway Child is a read-only planner for the three Gateway-owned files from the exact immutable Gateway commit pinned by Bootstrap. Bootstrap remains the composite parent and sole owner of the combined digest, conflict decision, target PR, and final manifest update.

## Repository merge settings (GH-024)

Use `rest.repository.auto_merge.update` for repository-level merge settings. It always requires `allow_auto_merge` and may also set `delete_branch_on_merge`. This is separate from enabling Auto-merge on an individual pull request.

Before submitting a request:

1. Obtain explicit administrator authorization for the exact repository settings in the request. The operation may change only `allow_auto_merge` and, when supplied, `delete_branch_on_merge`.
2. Qualify the configured Gateway instance and exact target through GH-022. Require the exact repository ID, public/private visibility match, App installation identity, and `administration:write` permission. A qualification for another repository or a read-only permission set is insufficient.
3. Verify that the exact consumer-pinned Skill version documents GH-024. If the operation is absent from that immutable Skill pin, stop and complete a reviewed Skill/lock upgrade before mutation.
4. Verify the deployed Gateway registry, strict request schema, handler, and current runtime SHA. Catalog documentation or a previous acceptance on a different target is not target permission evidence.

Request contract:

```text
gateway-request:v1
{
  "schema_version": 1,
  "request_id": "unique-request-id",
  "operation": "rest.repository.auto_merge.update",
  "target": {
    "repository": "OWNER/REPOSITORY"
  },
  "params": {
    "allow_auto_merge": true,
    "delete_branch_on_merge": true
  }
}
```

`allow_auto_merge` is required. `delete_branch_on_merge` is optional for backward compatibility. Each supplied value must be a strict boolean. The executor reads the exact target repository, patches only supplied fields whose values differ, then independently reads back every requested field. Omit `delete_branch_on_merge` when the request is intended to change only repository-level Auto-merge.

Require all of the following before recording success:

- A terminal `gateway-result:v1` for the exact request ID, with `status=ok`, operation `rest.repository.auto_merge.update`, exact target repository, and `data.verified=true`.
- Independent read-back of the exact target repository metadata showing every requested value exactly.
- Evidence that merge methods, rulesets, branch protections, required checks, review requirements, and merge-queue policy were not changed by this operation.

Record `APPLIED_VERIFIED` only after both terminal result and independent read-back pass. Queue admission, preview success, workflow dispatch, or a result from a different target is not success. Missing `administration:write`, incompatible Skill pin, unknown installation identity, or mismatched read-back must fail closed.

Missing `administration:write`, an incompatible Skill pin, unknown installation identity, or unavailable/mismatched read-back must remain `FORBIDDEN`/`BLOCKED`/`UNKNOWN` as appropriate; stop without a direct API, PAT, local CLI, or protection-bypass fallback.

After repository-level merge settings are verified, each PR still requires its own separate per-PR Auto-merge action, supported merge method, exact-head checks, reviews, and all repository protections.

## Guarded repository default-branch update (GH-026)

Use `rest.repository.default_branch.update` only for an explicitly authorized default-branch migration after the target history and required governance checks are ready.

The request must bind exactly:
- `expected_current_default_branch`: the full current branch name observed during preflight.
- `default_branch`: the exact existing target branch name.
- `expected_target_sha`: the full lowercase 40-character SHA of that target branch.

The Gateway verifies the exact target repository identity, current default branch, target ref existence, and target SHA. It re-reads both the current default and target ref immediately before writing, then patches only `default_branch`. It independently reads back repository metadata and the target ref and reports success only when both the new default and target SHA match exactly. A stale default or target SHA returns a structured error without mutation.

This is a high-risk repository administration operation requiring `administration:write` and an allowlisted authenticated actor. It does not update or delete refs, change rulesets or branch protections, bypass PR requirements, force-push, or mutate any other repository setting. Never use a PAT or direct API fallback; submit it through the normal Gateway Issue Inbox and verify the final result comment and independent target read-back.


## Owner standing authorization for GH-005

For the configured owner and repositories owned by that exact account, Gateway loads the protected `config/owner-standing-branch-policy.json` and verifies the authenticated Issue actor ID/login plus the target repository owner. A successful match creates an internal policy attestation bound to the policy version and SHA-256 digest. Agents must not create or close a batch authorization Issue and must not send `batch_authorization_issue_number`, `batch_authorization_sha256`, `batch_authorization_default_branch`, `confirm_no_linked_issue_work`, or repeated race acknowledgements for covered targets.

The Apply executor derives linked-work safety from its complete live PR/Issue/workflow preflight. It still requires the exact branch SHA and default-branch SHA, rejects default/protected refs and active dependencies, checks unique tree content, revalidates both SHAs immediately before delete, serializes each ref mutation, and verifies read-after-delete. The policy records the non-atomic SHA-preflight/delete limitation once; it does not make the GitHub endpoint atomic.

For `DISCARD`, the policy removes the repeated confirmation flag, not the evidence requirement: the lifecycle evidence must explain why the unique content is obsolete, superseded, duplicated, unwanted, or already integrated. A target outside the exact owner scope remains subject to the existing explicit single-ref or closed-batch authorization path. Repository protections, privacy checks, and permissions always take precedence.


## Repository Actions execution policies (GH-003)

The constrained REST transport supports only these exact repository Actions policy routes:

- `GET /actions/policies` — list policies, including inherited policies (`has_parents=true`).
- `GET /actions/policies/{positive_integer_id}` — read one policy.
- `POST /actions/policies` — create a repository-owned policy.
- `PUT /actions/policies/{positive_integer_id}` — update an existing repository-owned policy with an exact stale-state precondition.
- No DELETE route is registered.

GitHub's current REST API requires repository `Administration:write` for policy list/get as well as create/update. This is the minimum permission the API exposes; GET remains non-mutating. Mint the installation token for the exact target repository only. Do not claim that `Administration:read` is sufficient for these endpoints.

Policy bodies are deliberately narrow: active enforcement, exact workflow-file paths in `conditions.workflow_path.include`, explicit exclusions, and only the supported `restrict_action_events` and `restrict_actions_actors` rule types. Reject wildcard/broad workflow scopes, unsupported rule types or parameters, duplicate names, and overlapping policies.

Always inspect the full policy inventory with inherited policies included. If an overlapping policy has `source_type` other than `Repository`, it is owned by an organization/enterprise layer and is read-only here; stop and report the higher-level policy rather than pretending a repository policy can override it. If another repository-owned policy overlaps, update that exact policy rather than creating an ambiguous duplicate.

For updates, compute `expected_policy_sha256` from the exact policy read-back. The executor re-reads the policy and inventory, rejects stale digests and overlapping policies, and requires the new body to preserve the existing name, enforcement, conditions, and every existing rule. Only additive rule changes are allowed. Caller-controlled query parameters are rejected so inherited policies cannot be hidden with `has_parents=false`.

After create/update, independently read the policy back and verify the exact requested name, enforcement, conditions, and rules. A successful HTTP response alone is not acceptance. For the narrow remediation described in the linked issue, allow only the explicitly reviewed PR event and actor ID, and scope the policy to the exact required workflow files; do not broaden to all workflows or events.


## Repository merge-method settings (GH-027)

Use `rest.repository.merge_settings.update` only for the repository's merge-method booleans: `allow_merge_commit`, `allow_rebase_merge`, `allow_squash_merge`, and `delete_branch_on_merge`. This operation is separate from GH-024; it must never accept or modify `allow_auto_merge`.

Require explicit administrator authorization for the exact target and requested fields, a current GH-022 qualification for that repository with `administration:write`, and a consumer Skill pin that documents GH-027. Supply at least one allowlisted field and strict JSON booleans only. Unknown keys, empty requests, and non-boolean values are rejected. The executor reads the exact target repository, records prior values, patches only supplied fields that differ, preserves all omitted fields, and independently reads back every requested value. `allow_update_branch` is intentionally unsupported until its repository PATCH contract is confirmed.

A successful result must be terminal `gateway-result:v1` for the exact request ID and target, with `status=ok`, operation `rest.repository.merge_settings.update`, and `data.verified=true`. Independently verify the exact target's requested settings before recording live acceptance. Code and unit tests alone do not constitute App-backed live acceptance.


## Installation rate-limit snapshot (GH-028)

Use `rest.rate_limit.get` to capture a read-only, installation-scoped GitHub REST API budget snapshot. The required target repository selects and identity-preflights the App installation; the operation requests `metadata:read` only and makes one `GET /rate_limit` call.

Request:

```json
{
  "schema_version": 1,
  "request_id": "gateway-rate-limit-snapshot-20261226-01",
  "operation": "rest.rate_limit.get",
  "target": {"repository": "owner/repository"},
  "params": {}
}
```

The result contains only allowlisted resource buckets and the integer fields `limit`, `remaining`, `reset`, and `used`. A complete snapshot requires `core`, `search`, and `graphql`; malformed or missing required buckets fail closed. Use the associated API-usage artifact's `captured_at` as the observation time.

This endpoint does **not** expose a generic release-asset Upload budget or a Secondary rate-limit budget. Do not treat `code_scanning_upload` as release-asset Upload, infer a missing bucket, or deliberately trigger a secondary limit. Upload headroom can only be recorded from a legitimate upload response; secondary-limit evidence can only be recorded from a natural provider response.


## Per-pull-request Auto-merge (GH-029)

Use `rest.pull_requests.auto_merge.enable` to enable GitHub Auto-merge on one exact pull request. This is distinct from repository-level GH-024. The operation requires both `contents:write` and `pull_requests:write` on the exact target installation; GitHub's App-backed `enablePullRequestAutoMerge` GraphQL mutation requires both.

Request contract:

```text
gateway-request:v1
{
  "schema_version": 1,
  "request_id": "unique-request-id",
  "operation": "rest.pull_requests.auto_merge.enable",
  "target": {
    "repository": "OWNER/REPOSITORY"
  },
  "params": {
    "pull_number": 123,
    "expected_head_sha": "0123456789abcdef0123456789abcdef01234567",
    "merge_method": "squash"
  }
}
```

The Gateway performs a fixed sequence:

1. Read the exact target repository, bind its node ID from that target-scoped REST response, then use a fixed GraphQL query to verify `autoMergeAllowed=true` and the selected repository merge-method field (`mergeCommitAllowed`, `squashMergeAllowed`, or `rebaseMergeAllowed`) is already true. GH-029 never changes repository settings.
2. Read the exact PR from the target repository. Require matching PR number, target repository for both head and base, open/unmerged state, non-draft state, exact current head SHA, and `mergeable=true` with `mergeable_state=blocked`. GitHub's live `enablePullRequestAutoMerge` mutation rejects `unstable`; treat it as a failing/unstable check state and reject it before any mutation. A `clean` state is `AUTO_MERGE_NOT_APPLICABLE` because GitHub considers the PR immediately mergeable; dirty, behind, unknown, stale, and fork-head cases also fail closed.
3. Read the PR's GraphQL state using the node ID from that exact REST response. If Auto-merge is already enabled with the same method, return verified idempotent success. If a different method is already selected, reject without changing it.
4. Invoke only the fixed `enablePullRequestAutoMerge` mutation with the exact PR node ID, requested merge method, `expectedHeadOid`, and the Gateway request ID as `clientMutationId`.
5. Independently query the same PR node and verify it remains open, non-draft, at the exact expected head SHA, with Auto-merge enabled using the exact requested method.

Supported methods are `merge`, `squash`, and `rebase`, subject to the target repository's existing settings. The operation never directly merges the PR, bypasses protections, changes merge methods, updates the PR branch, modifies reviews, or enqueues a merge queue. GitHub remains responsible for required checks, reviews, and branch protections.

GH-029 is a dedicated executor operation, not a generic GraphQL tunnel. Keep GH-004's reviewed mutation allowlist unchanged (`createIssue`, `createPullRequest`, and `createRef`). Never accept a caller-supplied GraphQL document, repository node ID, or arbitrary mutation variables for GH-029.

A successful unit test or code merge is not live App acceptance. Record the exact target, source Issue, workflow run, request ID, PR number/head SHA, selected method, and independent read-back before marking the capability live-verified.
