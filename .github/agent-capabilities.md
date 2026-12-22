# GitHub Agent Gateway capabilities

This repository implements the self-hosted GitHub Agent Gateway. The current public execution surface is the Gateway Issue Inbox, backed by GitHub Actions and the operation registry in `gateway/api_contract.py`.

## Current execution model

- Request transport: one Issue in the operator's Gateway fork, using the `gateway-request:v1` marker and `schemas/gateway-request-v1.schema.json`.
- Authentication: actor identity is derived from the GitHub Issue event and checked against the fork-local trusted actor allowlist.
- Target authorization: the Gateway verifies the exact target repository is included in the operator's GitHub App installation.
- Credential handling: a short-lived installation token is minted for one target repository and the minimum permissions required by the registered operation.
- Execution: only registered REST and bounded GraphQL operations are accepted; no arbitrary URL, host, shell command, or unrestricted GraphQL is exposed.
- Results: the request Issue receives a sanitized result and exact workflow correlation. A preview or dispatch is not operation success.

## Capability source of truth

- Human-readable status: `docs/product/capabilities.md`.
- Machine-readable capability contract: `docs/reference/gateway/github-app-capabilities.json`.
- Exact API and parameter registry: `gateway/api_contract.py`.
- Endpoint-level status and official API references: `docs/reference/gateway/github-api-endpoint-catalog.json`.

A capability is not generally available merely because code exists. Check its evidence status, required App permission, target installation scope, and owner/organization scope before claiming support.

## Security boundary

- The operator owns the GitHub App, App ID, private key, and trusted actor allowlist.
- Target repositories never receive the Gateway private key, JWT, installation token, or project PAT.
- Repository operations use repository-scoped installation tokens; organization-owned Projects v2 additionally requires an explicit Organization Projects permission grant.
- GitHub repository rules, branch protections, organization policies, and target-owned workflow controls remain authoritative.
- Missing permissions are denied; Gateway never retries by broadening permissions.

## Verification

Run the repository test suite with Python 3.12+:

```bash
python3 -m unittest discover -s tests -v
```

Live acceptance evidence is recorded in the machine-readable capability contract. Evidence from the upstream operator's App does not configure or verify a new fork.


## Bootstrap adoption (GH-021)

- **Operation:** `bootstrap.adoption` over Gateway Protocol v1.
- **Post-merge administration audit:** `bootstrap.adoption` with `operation=repository_admin_audit`, exact `merged_pr_number` and `merge_sha`; read-only API requests using `contents:write`, `pull_requests:read`, and `administration:read` (GitHub requires Contents:write to expose merge-related repository settings; Gateway performs GET requests only). The audit reads the manifest at the merge SHA plus current repository settings, active rulesets, and default-branch protection. It returns `MATCH`, `NEEDS_UPDATE`, `NOT_CONFIGURED`, `FORBIDDEN`, or `UNKNOWN`; it never invokes GH-024 or writes target state.
- **Manifest evidence record:** `bootstrap.adoption` with `operation=repository_admin_record` binds the exact terminal audit Issue/request, merged PR/SHA, destination base SHA, and idempotency key. It independently re-reads target settings, active rulesets, default-branch protection, and the current manifest; invokes the pinned pure Bootstrap evidence recorder; and creates/reuses a deterministic manifest-only branch and normal PR. Target permissions are `contents:write`, `pull_requests:write`, and `administration:read`; a separate Gateway control token supplies `issues:read`. It does not mutate repository settings or write the default branch. Optional prior GH-024 evidence requires the GH-024 request Issue itself to be authored by the authenticated actor, target-bound, and explicitly request `allow_auto_merge=true`; only one correlated terminal `ok` result with `verified=true` plus independent current read-back true can produce `APPLIED_VERIFIED`. Failed, forbidden, or unknown results remain `UNKNOWN` even when a later read-back is true. App-backed fleet acceptance completed on 2026-12-18: all 11 configured adopter audits and manifest-only evidence PRs are merged, and every current target manifest was cross-checked against the fleet report. All 11 audit statuses are `NOT_CONFIGURED` because the legacy manifests have `desired=null`; this is not an inference that settings are absent. Repository settings, active rulesets, and branch-protection state were read successfully for every target; no `UNKNOWN` or `FORBIDDEN` result occurred and no repository settings or protections were changed. Fleet report: https://github.com/mojtaba-arvin/github-repository-bootstrap/blob/main/reports/repository-administration/fleet-report-2026-12-18.json.
- **Pinned source:** new initial-adoption Preview/Apply checks out the canonical Bootstrap implementation from the fixed public repository at immutable Bootstrap v0.2.16 release commit `9c9ee1d4e5d7c2e9502c37b5c2a2d93808f3cc4e` (release manifest binds functional source `a1fea4797db51a197f85d81ac6398cbc85ebc876`); legacy Bootstrap v0.1.0-dev.19 commit `5a970416f0ad503f5f91aca231ab87ec5e30e6cb` is accepted only for an already-bound Apply carrying the exact READY Preview destination SHA, plan digest, and idempotency key. Gateway product VERSION is `0.1.5`; canonical self-adoption is separately pinned to immutable Bootstrap dev39 Release SHA `f86f6faaf069fbe7cd93a09f551dd294aa63e5cb`. Existing schema-v2 adopters use current immutable Template Update source `e395d8b0fc1d78371b4bf6d27788b05575667fe0` (Bootstrap v0.2.2 stable-release functional source snapshot); the earlier Bootstrap v0.2.1 source snapshot `e6bae7a2be0bb20ce78536e1da6869564685a3db` remains compatibility-only for already-bound work; previous Bootstrap v0.2.1 source revisions `d353cfce18f9e16836dd86541a3119de4c73392a` and `8d648c91cca290e0b238747093491fce6d87f764` remain compatibility-only for already-bound work; previous Bootstrap RC4 source `72f917ac2071e26f844f4fe1925f4413095052fc` and prior source `47134b8ad0ead59fcb87e240bb7b8686db746754` remain compatibility-only; previous Bootstrap `0.1.0` source `7bd2cdee2d3b89c762b50ed0cc1c8e611951138f` remains compatibility-only; previous dev39 source `855b8b796a7ecb782570266475470bb7037714dc` and other historical dev39 sources `39b749e51aeef586c893a0ffdf7b48bf69c0f819`, `7611a5c81fa3740fc9f0304093738dcd28a6dde4`, and `2398ec4005e3a87c88fa6e07af683da70174623d`, plus previously approved dev34 source `8d41897a096cb8377b26150914ca40a962114134`, and immutable Bootstrap source `84514874908d5c7c8ef37d07a4058dd477c853fe` (which pins Gateway child `0.1.1-rc.3`) remains a historical compatibility source; Bootstrap PR #782 merge commit `bff8eb83638b51bce4c0461a912366bf074322fc` is an additional compatibility-only source for the RC4-to-RC5 manifest migration; Bootstrap PR #793 merge commit `47134b8ad0ead59fcb87e240bb7b8686db746754` is the exact final RC5 consumer template snapshot; Bootstrap PR #791 merge commit `701ac02bd2049019c01ac9ebf25c587f6ff518b9` is revoked because it pinned the earlier pre-release snapshot. Bootstrap PR #766 merged at `5c468f20afccada6c513326c85adf35be7fa642b`; Bootstrap v0.2.0 pinned Gateway `0.1.1` at `5b34eb3008920a73ecaa1c714e2593ffe5b271e4`; Bootstrap v0.2.2 pins stable Gateway `0.1.2` at `3ea399043c2cddc7610c15ce75771ba18af09a49`. This child-pin update is separate from the Gateway's pinned Template Update engine source. Targets without a manifest retain initial adoption. Callers cannot select any other revision.
- **Preview parameters:** exactly `contract_version=1`, `operation=preview`, `source_commit=9c9ee1d4e5d7c2e9502c37b5c2a2d93808f3cc4e`, and `profile=standard-agent`; read-only with `contents:read`, `issues:read`, and `pull_requests:read`.
- **Apply parameters:** the same contract/source/profile fields with `operation=apply`, plus the exact Preview `destination_base_sha`, Bootstrap's `composite_plan_digest` as `plan_digest`, and a unique `idempotency_key`. New Apply uses v0.2.16; the legacy dev19 source is accepted only when those exact Preview bindings are supplied for already-bound work. The protected workflow requests `contents:write`, `workflows:write`, `issues:write`, and `pull_requests:write` for the exact target; token minting fails if the installation does not grant the requested subset.
- **Existing-adopter Template Update:** use `operation=template_update_preview` with `source_commit=9c9ee1d4e5d7c2e9502c37b5c2a2d93808f3cc4e` for new Preview requests; the earlier Bootstrap v0.2.1 source snapshot `e6bae7a2be0bb20ce78536e1da6869564685a3db` remains compatibility-only for already-bound work; previous Bootstrap v0.2.1 source revisions `d353cfce18f9e16836dd86541a3119de4c73392a` and `8d648c91cca290e0b238747093491fce6d87f764` remain compatibility-only; previous Bootstrap RC4 source `72f917ac2071e26f844f4fe1925f4413095052fc` and prior source `47134b8ad0ead59fcb87e240bb7b8686db746754` remain compatibility-only; previously approved source 7cff4fc14c81933641b7f87359b30574382e6f47 and previous dev39 SHAs `855b8b796a7ecb782570266475470bb7037714dc`, `7611a5c81fa3740fc9f0304093738dcd28a6dde4`, and `2398ec4005e3a87c88fa6e07af683da70174623d`, plus the previously approved dev34 SHA `8d41897a096cb8377b26150914ca40a962114134`, remain accepted for compatibility. Preview is read-only and binds the exact destination base and composite plan digest. Compatibility-only source policy: Preview with a non-primary source requires the exact existing_pr binding; Apply may retain a compatibility-only source only with the exact prior Preview destination_base_sha, plan_digest, and idempotency_key. New Preview requests without existing_pr must use 9c9ee1d4e5d7c2e9502c37b5c2a2d93808f3cc4e. Apply uses `operation=template_update_apply`, the same stable source SHA `9c9ee1d4e5d7c2e9502c37b5c2a2d93808f3cc4e`, exact Preview `destination_base_sha`, `plan_digest`, and `idempotency_key`; new-PR Apply requires `contents:write`, `workflows:write`, `issues:write`, and `pull_requests:write`. When `existing_pr` is supplied, Preview/Apply bind the exact existing PR/Issue/branch/head and inspect repository merge methods plus active base-branch rulesets. Only this existing-PR mode adds `administration:read`; Preview otherwise remains read-only. Apply uses a single-parent commit when the destination base is already an ancestor, rejects incompatible rebase-only/linear-history parentage before writes, and performs bounded read-after-write reconciliation of the exact branch, PR, linked Issue, commit marker, parent list, base SHA, and planned tree without replay. This route is separate from the dev19 legacy initial-adoption profile.
- **App identity:** `GATEWAY_APP_ID` and `GATEWAY_APP_PRIVATE_KEY` are consumed only by the protected GitHub App token action, which creates the short-lived JWT and target-scoped Installation Token. GH-022 verifies the App ID, installation ID, exact target repository ID/scope, and the operation-specific minimum permissions before Bootstrap Preview/Apply. The GH-022 permission-key allowlist includes `workflows` for exact workflow-file write qualification.
- **Child execution:** Gateway reads the three `bootstrap_child_files` from the exact Gateway commit pinned by Bootstrap, validates the manifest/tree/modes and source digests, builds the Gateway `BOOTSTRAP_CHILD v1` plan, then adapts it to the pinned Bootstrap adoption input schema. The child is read-only and declares all execution flags false.
- **Target writes:** the Gateway `BOOTSTRAP_CHILD v1` CLI is read-only and returns the verified three-file plan. Bootstrap's parent validates that result, then creates the tracking Issue, adoption commit/ref/branch, and PR using the exact target-scoped App Installation Token with `GH_TOKEN == GH_APP_TOKEN`. The workflow token is used only for Gateway Inbox/audit work and Gateway-source reads. The result carries the real child validation and Bootstrap composite digest; no `NOT_RUN` fallback is accepted.
- **Safety:** actor comes from the authenticated Gateway Issue event; Apply is serialized per target, replay-checked, stale-base guarded, PR-only, and read-back verified. Private keys, JWTs, and Installation Tokens never enter destination files, result payloads, logs, or artifacts.
- **Acceptance:** exact-head CI and live App-backed Preview/Apply against a non-template destination remain required before claiming end-to-end acceptance.


### Existing schema-v2 adopters — Gateway-owned Template Update

The same registered `bootstrap.adoption` operation has a separate, explicitly versioned existing-adopter mode. It does not reuse the legacy adoption engine or dispatch a target-local workflow.

- **Pinned source:** `mojtaba-arvin/github-repository-bootstrap` at immutable Bootstrap v0.2.2 stable-release functional source snapshot `e395d8b0fc1d78371b4bf6d27788b05575667fe0`; the earlier Bootstrap v0.2.1 source snapshot `e6bae7a2be0bb20ce78536e1da6869564685a3db` remains compatibility-only; previous Bootstrap v0.2.1 source revisions `d353cfce18f9e16836dd86541a3119de4c73392a` and `8d648c91cca290e0b238747093491fce6d87f764` remain compatibility-only; previous Bootstrap v0.2.0 and RC5 revisions remain compatibility-only; previous source `7bd2cdee2d3b89c762b50ed0cc1c8e611951138f` remains compatibility-only; prior dev39 `855b8b796a7ecb782570266475470bb7037714dc`, `39b749e51aeef586c893a0ffdf7b48bf69c0f819`, `7611a5c81fa3740fc9f0304093738dcd28a6dde4`, and `2398ec4005e3a87c88fa6e07af683da70174623d`, and dev34 `8d41897a096cb8377b26150914ca40a962114134`, plus RC4-to-RC5 migration source `bff8eb83638b51bce4c0461a912366bf074322fc`, remain accepted for compatibility; interim source `701ac02bd2049019c01ac9ebf25c587f6ff518b9` is revoked. Self-adoption uses immutable Bootstrap dev39 Release commit `f86f6faaf069fbe7cd93a09f551dd294aa63e5cb`; the legacy initial-adoption pin above remains dev19.
- **Preview:** `contract_version=1`, `operation=template_update_preview`, and `source_commit=e395d8b0fc1d78371b4bf6d27788b05575667fe0` for new Preview requests (previous Bootstrap v0.2.1 source revisions `d353cfce18f9e16836dd86541a3119de4c73392a` and `8d648c91cca290e0b238747093491fce6d87f764` remain compatibility-only; historical dev39 and dev34 revisions remain compatibility-only); existing adopters require `contents:read`. If `existing_pr` is supplied, Preview also requires `issues:read` and `pull_requests:read` and binds the exact open PR, tracking Issue, head branch, and head SHA. Preview returns the composite plan digest, exact destination base SHA, changed path set, merge-base evidence, and payload-bound idempotency key; it must report `no_writes=true` and `writes_performed=false`.
- **Apply:** `contract_version=1`, `operation=template_update_apply`, the same source SHA, and the exact Preview `destination_base_sha`, `plan_digest`, and `idempotency_key`. Existing-adopter updates require `contents:write`, `workflows:write`, `issues:write`, and `pull_requests:write`. If `existing_pr` is supplied, the minimum is `contents:write`, `workflows:write`, `issues:read`, and `pull_requests:read`: update the same PR branch with a non-force fast-forward merge commit, never create a new Issue/branch/PR, and never write the default branch. The registered Template Update Apply permission set includes `workflows:write` because managed changes can include `.github/workflows` paths; GH-022 qualification must accept and verify that exact grant.
- **Execution:** the protected Gateway workflow mints the exact target-scoped write token and a separate read-only Gateway Child token from the same App installation. The adapter rebuilds the Child result and Preview before Apply, rejects stale base/digest/key, injects only the trusted actor-map commit identity, then invokes Bootstrap's `template_update_contract.py` through the caller-injected App-backed client.
- **Writes and verification:** Bootstrap creates/reuses one tracking Issue, branch, and PR; it never writes the default branch or auto-merges. Read-back verifies the PR head, exact changed paths, Git blob type/mode, and content digests. Ambiguous post-write failures are returned as `PARTIAL` and require reconciliation; they are never reported as success.
- **Credential boundary:** no destination-local `github.token`, `GITHUB_TOKEN`, PAT, or target workflow is used for Template Update writes. The Gateway App owns token minting; Bootstrap remains credential-agnostic.
- **Acceptance:** contract/adapter tests and exact-head CI are required; live acceptance on the named consumer is separate and remains pending until Preview, Apply, PR CI, and Manifest read-back all pass.

## Bootstrap self-adoption (GH-021)

- **Target:** the canonical `mojtaba-arvin/github-repository-bootstrap` repository only.
- **Engine/source release:** `source_commit` must equal the Gateway-approved immutable Bootstrap self-adoption source commit (`BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT`, immutable commit `f86f6faaf069fbe7cd93a09f551dd294aa63e5cb` (Bootstrap VERSION `0.1.0-dev.39`)) and resolve to the published GitHub Release whose API metadata reports `immutable: true`; its tag must resolve to the same full commit SHA. The legacy `bootstrap.adoption` source pin remains separate.
- **Candidate:** `candidate_commit` is a distinct full SHA descended from the source release; it must have been created after the release publication timestamp. Gateway checks ancestry and creates a detached candidate worktree.
- **Preview:** read-only; returns a deterministic `plan_digest` bound to the release tag/SHA, candidate SHA, exact destination base SHA, and exact updated manifest bytes.
- **Apply:** requires the exact Preview `destination_base_sha`, `plan_digest`, and unique `idempotency_key`. It recomputes the plan and fails closed on any mismatch.
- **Write set:** `bootstrap-manifest.json` only. Managed file contents, modes, and ownership classifications are preserved. The candidate must descend from the immutable release; Apply binds the exact destination base returned by Preview, which may be newer than the release, and revalidates that base and the plan digest before creating the manifest-only PR.
- **Permissions:** Preview requests `contents:read`; Apply requests only `contents:write`, `issues:write`, and `pull_requests:write` for the exact target repository.
- **Execution:** Gateway injects its target-scoped App HTTP client into the pinned Bootstrap engine. Apply supplies commit author/committer metadata only from the trusted actor map. No destination workflow token, user PAT, or implicit CLI identity is used.

## Gateway instance qualification (GH-022)

- **Operation:** `gateway.instance.qualify` over Gateway Protocol v1.
- **Parameters:** the complete operator-selected `instance_config` object and an explicit `required_permissions` map. No tokens, private keys, installation IDs, or arbitrary URLs are accepted.
- **Permission-scope interpretation:** GH-022 attests only the exact levels requested in `required_permissions`; it is not an exhaustive inventory of the App manifest or all installation grants. A successful `administration:read` qualification proves read-level token minting only and says nothing about whether `administration:write` is available. Before declaring a permission blocker, derive the operation's minimum from the live `gateway/api_contract.py` registry and qualify that exact level (for example, `administration:write` for GH-014 ruleset mutations). Keep App-configured permissions, installation-granted permissions, operation-token requested permissions, and connector/tool limitations distinct. If exact-level token mint succeeds but a mutation fails, diagnose its HTTP result and read-back; do not attribute the failure to a grant based on an earlier lower-scope qualification.
- **Read boundary:** the Gateway workflow token reads the selected Gateway repository by numeric ID, verifies the explicit locator resolves to the same ID, and reads the pinned commit, `VERSION`, and canonical Skill. The exact-target App token reads target metadata and its repository scope through `GET /installation/repositories`; App ID and installation ID are taken from the protected token-mint action outputs. Successful token creation with the requested permission subset is the grant evidence. Do not call JWT-only `GET /installation` with an installation token.
- **Result:** structured `GATEWAY_INSTANCE_QUALIFIED` or stable `GATEWAY_*` failure code/stage. A failed qualification is never converted to success.
- **Safety:** GET-only; no Issue, branch, commit, PR, workflow dispatch, or merge. Existing public-Inbox visibility preflight remains authoritative and rejects private/internal/unknown targets.
- **Acceptance:** self-adoption Preview #7957 returned READY; Apply #7964 created Bootstrap PR #744, merged at `66ae9f0c6672d5aa416937b6e15b92d3904ba40e`, and manifest read-back confirms `SELF_ADOPTED`. Legacy initial-adoption dev19 Preview #7942 returned READY with a read-only child qualification and no writes. Its Apply #7967 was correctly blocked before mutation because m3u8 had Issues disabled and no supported Issue-title policy; a second Preview #7968 was blocked by destination-owned path/package-closure conflicts. GH-021 is therefore bounded, not universally accepted: initial-adoption Apply on an eligible destination and existing-PR in-place Template Update/replay remain pending.

<!-- github-agent-gateway:required-operation-routing:start -->
## Required operation routing — do not stop at Connector capability gaps

### Canonical Gateway lifecycle Skill

For an existing Gateway installation, first read `.github/agent-gateway-skill.json`. Resolve the configured source repository through the exact `repository_config` and `repository_field` in that lock; resolve the pin through `source.ref_field`, then load `source.path` at the exact immutable `source.ref`. Confirm that `source.ref` equals `.github/agent-gateway.json`'s `gateway_ref`, and that the lock's `version` matches `VERSION` at that same source commit. Never load a floating branch/tag or silently substitute a local copy. A missing lock is expected during first-time INSTALL: use only the already-loaded, immutable, qualified Skill source and the operator-selected Gateway repository, then create the lock in the installation PR. Never infer or silently default the source repository. If an existing lock, configured repository, or pin is inconsistent, report the exact audit state and do not perform an upgrade until source qualification succeeds.

This section is an installed consumer instruction. Follow it even when the canonical Gateway Skill is not loaded in the current conversation.

**Choose the execution path from the requested operation's meaning, not from the list of direct GitHub Connector actions.** A missing direct action for a privileged operation is a reason to use the central Gateway, not a reason to abandon the task or improvise a raw API/CLI mutation.

### Routing decision

1. Classify the requested action before checking tool availability:
   - Routine collaboration and ordinary reads (read files, inspect Issues/PRs, create/comment on Issues/PRs, apply an existing Issue label) may use the connected GitHub integration when supported and authorized.
   - Privileged repository administration (delete a branch/ref, change repository metadata/template flag, manage rulesets or milestones, manage Environments, dispatch an allowlisted workflow, or another operation in the Gateway catalog) must be evaluated against the central Gateway catalog first.
   - Repository-local inspect/test/build execution uses task-v1 only.
2. For a privileged operation, read `.github/agent-gateway.json`. Its `gateway_repository` is the operator-selected Gateway Issue Inbox. Do not infer it from the target owner, the current repository, a prior unrelated conversation, or the upstream author's repository. If it is null/missing/invalid, stop before any Inbox write and ask the operator for the exact `OWNER/REPOSITORY`; do not silently fall back to upstream.
3. Inspect the configured Gateway's live `docs/product/capabilities.md` and `gateway/api_contract.py`. If the exact operation is registered, continue through Gateway even when the active direct Connector does not expose a matching delete/admin action. Do not invent a direct tool name or report that the operation is impossible solely because the Connector lacks it.
4. Before creating an Issue, use the authenticated GitHub integration to read actual metadata and `visibility` for both the configured Gateway and exact target. A public Gateway may receive only a positively verified public target. For private/internal/unknown targets, do not disclose the target identifier, ref, SHA, or payload in a public Inbox. Use an authorized private Gateway if configured; otherwise stop with the precise privacy blocker. Never rely on post-submission redaction.
5. Confirm the target is included in the Gateway App installation and the current GitHub actor is trusted. Derive exact minimum permission levels from the live registered operation before qualification. If using GH-022, pass those exact levels in `required_permissions`; its attestation covers only the requested levels. Never infer that a higher write grant is absent from a successful read-only qualification. Distinguish App-configured grants, installation grants, operation-token scope, and connector/tool limitations. Missing exact-level grants or unknown state fail closed; never broaden permissions or bypass target protections.
6. Create exactly one Issue in the configured Gateway repository using `gateway-request:v1`, the exact registered operation and parameters, and a unique request ID. Do not put credentials or actor identity in the body.
7. Read the same Issue until its `gateway-result:v1` comment contains the same request ID and a terminal result. A preview, dispatch, or queued workflow is not success. Do not create a duplicate request while the original outcome is pending or ambiguous.
8. Independently perform target read-back by reading the target resource after a mutation when supported. For workflow dispatch, correlate the exact target run and verify its terminal conclusion. Report the exact result and any remaining race/verification limitation.

If the exact operation is not in the live Gateway registry, state the missing capability precisely. Do not substitute a direct connector/API/CLI mutation unless the user explicitly authorizes that fallback or Gateway is ineligible and the operation is not required to pass through Gateway.

### Task-v1 is not the privileged Gateway

The installed target-local task-v1 workflow is limited to `inspect`, `test`, and `build`, with `contents: read` and no secrets. It cannot delete refs or perform repository administration. Never try to extend it for privileged operations.

The Gateway Issue Inbox is not a native ChatGPT tool or MCP endpoint. ChatGPT uses the authenticated GitHub integration to create/read Issues in the configured Gateway repository. If that integration cannot access the configured Inbox, report that exact transport blocker; do not claim the Gateway was invoked.


### GH-022 — Gateway instance qualification

- **Operation:** `gateway.instance.qualify` over Gateway Protocol v1.
- **Purpose:** qualify the operator-selected Gateway repository, immutable commit and Skill version, exact target repository, and the target's App installation before a Bootstrap parent consumes Gateway-owned files or performs a later operation.
- **Parameters:** the complete non-secret `instance_config` from `schemas/gateway-instance-config-v1.schema.json` plus an explicit `required_permissions` map. The numeric App ID is identity metadata, not a credential. Never include a token, private key, JWT, installation ID, or actor identity in the request.
- **Permission interpretation:** the attestation covers only the exact levels requested; a read-only qualification is not evidence that a corresponding write permission is missing. Derive `required_permissions` from the exact registered operation before using GH-022 as a permission preflight.
- **Verification:** the protected Gateway workflow uses its read-only token for Gateway source reads and its exact-target App installation token for target metadata and `GET /installation/repositories`. The App ID and installation ID come from the protected token-mint action outputs. The operation never calls JWT-only `GET /installation` with an installation token.
- **Result:** require top-level `status: ok` and `data.qualification.status: GATEWAY_INSTANCE_QUALIFIED`; compare the returned Gateway ID/SHA/Skill version, App ID, target ID, installation ID, and explicit permission map. Every failure or mismatch stops the parent flow.
- **Safety:** GET-only; no target Issue, ref, commit, PR, workflow run, settings, or merge is created. A public Gateway qualifies public targets only; private/internal/unknown targets require an explicitly configured private Gateway and never fall back to a public Inbox.
- **Boundary:** qualification is not authorization for a later mutation. The parent still applies its own policy and obtains explicit user intent for high-impact actions.
<!-- github-agent-gateway:required-operation-routing:end -->


## Public personal-owner installation inventory (GH-023)

- **Operation:** `rest.installation.repositories.list` over the Gateway Issue Inbox.
- **Actor binding:** owner ID/login must match the authenticated actor on the re-fetched source Issue; the target must be an exact public repository owned by that actor and present in the same App installation.
- **Token exception:** only this operation mints an installation-wide token, with `metadata:read` and no repository write permission. It remains inside the protected Gateway workflow and is never passed to the target or returned.
- **Filtering:** paginate `/installation/repositories` to completion, reject duplicate/truncated/malformed inventory, and filter to explicitly public repositories owned by the actor before constructing any result. Private/internal/unknown records and counts are not emitted.
- **Result:** public repository immutable IDs and locators, verified owner, default branch, archived/disabled state, observation timestamp, and non-secret installation identity.
- **Acceptance:** live App-backed acceptance passed on 2026-12-12: [Gateway Issue #3001](https://github.com/mojtaba-arvin/github-agent-gateway/issues/3001) / [Apply run #48920184182](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48920184182) returned a complete one-page installation inventory, exhausted pagination, and sanitized output bound to the authenticated owner. Negative tests cover actor/target mismatch, private/internal redaction, collaborator exclusion, duplicate/truncated pagination, and malformed metadata. Each new fork must still verify its own App and installation.


**Existing-adoption PR binding:** optional `existing_pr` must contain exactly `pull_request_number`, `tracking_issue_number`, `head_branch`, and `head_sha`. Apply requires the same object as Preview. The canonical plan digest binds the PR delta, merge base, current default-branch SHA, and per-path merge evidence. Conflicts fail closed; an exact Apply replay is recognized by its commit marker and parent order and performs no additional writes.


## Repository process-pause flag (GH-025)

- **Operations:** `repository.process_pause.get` and `repository.process_pause.set` through the Gateway Issue Inbox.
- **Fixed scope:** only the non-secret `NEW_WORK_PAUSED` repository variable; the caller cannot supply a variable name or arbitrary value.
- **Parameters:** get uses an empty object; set accepts `{"value": true|false}` only.
- **Permissions:** Actions:read for get; Actions:write for set. Set is high-risk and requires explicit owner intent and Gateway manual review.
- **Result:** minimized boolean state, existence, and read-back verification; no unrelated variable values are returned.
- **Boundary:** generic GH-003 variable listing/mutation and all Actions Secrets operations remain unavailable.

## Repository default-branch update (GH-026)

- **Operation:** `rest.repository.default_branch.update` through the Gateway Issue Inbox.
- **Parameters:** exactly `expected_current_default_branch`, `default_branch`, and `expected_target_sha`; branch names must be safe Git refs and the target SHA must be a full lowercase 40-character commit SHA.
- **Preflight:** bind the exact target repository identity, verify the current default branch, resolve the requested existing branch, and require its SHA to match. Re-read both the repository default and target ref immediately before mutation.
- **Mutation:** high-risk and requires `administration:write`; PATCH only `default_branch`. Never alter refs, protections, rulesets, visibility, or other repository metadata.
- **Read-back:** independently fetch repository metadata and the requested branch ref; require the new default and target SHA to match exactly. A stale precondition returns a structured error without mutation.
- **Boundary:** no PAT, direct API fallback, branch deletion, force-push, protection bypass, or unrelated settings update.

