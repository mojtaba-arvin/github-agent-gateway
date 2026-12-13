# Capability catalog

The machine-readable contract at [github-app-capabilities.json](../reference/gateway/github-app-capabilities.json) and executable registry at `gateway/api_contract.py` are authoritative. This page summarizes the current code/evidence distinction for operators and agents.

## Status definitions

- **Live verified:** listed operations passed end-to-end testing through the App-backed Gateway path. A new fork must still verify its own App and installation.
- **Bounded live verified:** only explicitly listed REST routes/behaviors have live evidence; this is not unrestricted REST support.
- **Live verified with limitation:** the operation works, but the stated safety/atomicity limitation remains.
- **Code implemented / pending acceptance:** code or tests exist, but required live E2E evidence is incomplete. Do not present it as generally available.

## Capability status

| ID | Capability | Current evidence / boundary |
|---|---|---|
| GH-001 | Workflow dispatch | Live verified. Dispatch acceptance is not workflow success; target run must be correlated and inspected. Optional source-Issue/actor identity inputs are injected from the re-fetched, authenticated Issue context and cannot be caller-overridden. |
| GH-002 | Workflow run lookup and cancellation | Live verified. Cancellation requires Actions: write. |
| GH-003 | Generic REST | Bounded live verified for existing routes; exact registered method/path pairs and endpoint fields only. `PUT /pages` remains restricted to `build_type=workflow`. `GET/PUT /actions/permissions/workflow` are now registered with Administration:read/write; PUT accepts only `can_approve_pull_request_reviews`, preserves `default_workflow_permissions`, and verifies both by read-back. New workflow-permission routes have unit coverage; live App-backed acceptance is pending. Immutable-release routes also remain pending live App-permission acceptance. |
| GH-004 | Generic GraphQL | Live verified for repository-bound reads, reviewed mutations, permission validation, and bounded pagination. Not an arbitrary GraphQL tunnel. |
| GH-005 | Ref/branch deletion | Live verified with a non-atomic delete limitation. Requires Contents:write, Administration:read, Pull requests:read, Issues:read, and Actions:read for the complete lifecycle preflight. Preflight expected-SHA comparison, protection/PR/linked-Issue checks, active-workflow inventory, and bounded changed-path tree identity checks reduce risk (maximum 200 nonrecursive tree reads, each capped at 8 MB; all other responses retain the 1 MB cap); active workflow inventory is server-filtered to five active statuses at 20 records per page; incomplete/truncated path or workflow inspection fails closed. Unique tree content remains blocked under DELETE; the owner may choose lifecycle_disposition=DISCARD only with confirm_unique_content_discard=true after explicit review, and the result lists discarded paths. Archive tags are reserved for explicitly required recoverability. The explicit DISCARD path is unit/contract tested; live consumer acceptance remains pending. GitHub does not offer atomic compare-and-delete. |
| GH-006 | Repository label-definition lifecycle | Live E2E verified on Gateway and independent Consumer; create/read-back and deletion were exercised through the central Issue Inbox. The retired consumer-local label workflow artifact was removed through GH-006. |
| GH-007 | Tag lifecycle | Ordinary tags are live verified. Protected `v*` creation requests Contents:write plus Administration:write and is now live E2E verified on Bootstrap: Gateway Issue #3229 / run #48945494133 created `v0.1.0-dev.19` at the exact release commit and verified the annotated tag object read-back. The target's pre-existing tag ruleset already lists the Gateway App as its configured bypass actor; the operation did not modify the ruleset or add any bypass actor. The subsequent GitHub Release publication was read-back verified as `immutable: true` (Release ID `479249547`). |
| GH-008 | Release lifecycle | Live verified for listed operations; large assets use verified workflow-artifact upload. Inline Issue transport upload remains limited to 24 KB. Bootstrap dev19 was published as immutable prerelease Release `479249547` for tag `v0.1.0-dev.19`; read-back confirmed `immutable: true`, `prerelease: true`, and target commit `5a970416`. |
| GH-009 | Check-run diagnostics | Live verified for listed check-run and annotation readback behavior. |
| GH-010 | Deployment lifecycle and visibility | Live E2E verified on Gateway and independent Consumer. Create, list, status transitions, guarded delete, and terminal-only batch cleanup passed; Gateway cleanup removed 22 historical records and Consumer smoke lifecycle was created, retired, deleted, and read-back verified. |
| GH-012 | Repository metadata and Topics | Description, Topics, and the typed boolean `is_template` update are live E2E verified with read-back. Homepage URL support is implemented with HTTP(S)-only validation and read-back; live acceptance is pending. Topics update replaces the full list. |
| GH-013 | Governance inspection | Live verified for ruleset list/get. Missing or inaccessible governance data must not be interpreted as no protection. |
| GH-014 | Repository governance mutation | Live E2E verified on the Gateway and independent Consumer `django-api-versioning`: create/read-back, enforcement update, delete, and absence verification. Only repository rulesets are exposed; no arbitrary repository settings or organization/enterprise governance. |
| GH-016 | Inline PR review comment | Live verified for a current-head, changed-file line anchor. Stale anchors are rejected before write. |
| GH-017 | Issue milestones | Live E2E verified after merge: list/create/update/close/delete. Update read-back verified the requested fields; post-delete GET returned 404 and the executor reported `verified: true`. Exact-main push CI passed. |
| GH-018 | Organization Projects v2 | Code and unit coverage exist for discovery, fields, item mutations, and Organization ownership checks. Not production-enabled: live acceptance requires an Organization installation with Organization Projects permission. Personal user-owned Projects are excluded and are not substitute evidence. |
| GH-019 | Repository Environment lifecycle | Live E2E verified on Gateway and independent Consumer. List/get and guarded deletion passed; retired unused and temporary test Environments were deleted, while active protected Environments were preserved. |
| GH-023 | Public personal-owner installation inventory | Live App-backed acceptance passed on 2026-12-12: Gateway Issue #3001 / Apply run #48920184182 returned a complete one-page inventory, exhausted pagination, and sanitized output bound to the authenticated owner. Actor/target mismatch, private/internal redaction, collaborator exclusion, duplicate/truncated pagination, and malformed metadata remain covered by negative tests. The installation-wide metadata:read token is isolated to this operation and is never returned or logged. |
| GH-022 | Gateway instance qualification | Live App-backed qualification verified on Gateway main SHA `4a29ccc77d1ad29a9abbfc05d7724689924f3400` against Bootstrap repository ID `1486049318`; App/Installation `6081322/189590100`, `contents:read`, Skill/Catalog/routing digests, and attestation recorded in [Issue #869](https://github.com/mojtaba-arvin/github-agent-gateway/issues/869) and [Apply run](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48322766577). Qualification remains GET-only. A fresh qualification for the Bootstrap dev19 release path passed on Gateway dev39 in [Issue #3215](https://github.com/mojtaba-arvin/github-agent-gateway/issues/3215) and [Apply run](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48945177159), verifying App/Installation `6081322/189590100` and `contents:write`, `administration:write`, and `pull_requests:write`. The GH-022 request schema now accepts `workflows:write` so exact workflow-file write requirements can also be qualified. A live qualification for [PrefetchGuard](https://github.com/mojtaba-arvin/prefetchguard) also passed in [Issue #3173](https://github.com/mojtaba-arvin/github-agent-gateway/issues/3173) / [run #48944519722](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48944519722), verifying the exact existing-PR Apply scopes `contents:write`, `workflows:write`, `issues:read`, and `pull_requests:read` on repository ID `1477360575`. Bootstrap Adapter consumption of the versioned `BOOTSTRAP_CHILD` v1 contract remains pending integration acceptance. Read-only qualification resolves the configured Gateway by immutable repository ID, verifies the explicit locator redirect, pinned commit and Skill version, exact target identity/visibility, workflow-minted App/installation identity, exact target repository scope, and required permission grants. Uses the Gateway workflow token for Gateway reads and a single-target installation token for target evidence; never writes.
| GH-021 | Bootstrap repository adoption and self-adoption | Gateway control-plane VERSION is 0.1.0-dev.40; `bootstrap.adoption` pins composite-capable Bootstrap source `5a970416f0ad503f5f91aca231ab87ec5e30e6cb` (VERSION 0.1.0-dev.19): existing schema-v2 adopters use ownership-aware composite Template Update Preview/Apply; targets without a manifest retain initial adoption. Existing schema-v2 Template Update Preview/Apply and self-adoption are pinned to immutable Bootstrap v0.1.0-dev.19 Release SHA `5a970416f0ad503f5f91aca231ab87ec5e30e6cb`; legacy initial adoption is pinned to dev19. Preview requires Contents:read and binds the exact destination base, changed paths, and composite plan digest; existing-PR Preview additionally binds the exact open PR, tracking Issue, head branch/SHA, and merge base with Issues:read and Pull requests:read. Apply uses Contents, Workflows, Issues, and Pull requests write because the managed baseline includes `.github/workflows` files; existing-PR Apply uses Contents:write, Workflows:write, Issues:read, and Pull requests:read to update the same PR branch with a non-force two-parent merge commit, without creating a new Issue, branch, or PR, and verifies exact read-back. The schema-v2 composite route has App-backed Preview and PR-only Apply evidence on `agent-native` (Gateway dev23, Bootstrap source `5787401bc337cd9b8fee963022926f79613b50b3`), including independent SHA-256 audit and exact PR read-back. The legacy initial-adoption source pin is Bootstrap dev19 at `5a970416f0ad503f5f91aca231ab87ec5e30e6cb`; existing-adopter Template Update and self-adoption use the immutable dev19 Release above. Fresh live consumer acceptance on PrefetchGuard #359 is pending the dev40 source pin; #348 remains historical evidence. Initial adoption and separate self-adoption still require live acceptance. `bootstrap.self_adoption` is separately pinned to immutable Release SHA `5a970416f0ad503f5f91aca231ab87ec5e30e6cb` (Bootstrap v0.1.0-dev.19); it requires GitHub `immutable: true`, a later Candidate SHA, exact destination base and Preview digest, and produces a manifest-only PR. Self-adoption Apply uses trusted actor commit identity and requires only Contents, Issues, and Pull requests write. |
| GH-020 | Guarded PR branch update | Live E2E verified against the upstream Gateway and consumer `health-monitoring-helmet` after fixing stale `pull.base.sha` handling. Live base-ref updates on PRs #368, #378, and #390 verified `behind_by=0`; stacked PR #379 verified against its updated base. Requires Pull requests:write plus Contents:write on the exact same-repository head; merges base into head, not a rebase. The resulting App-authored merge commit may be rejected by a target's own commit-identity policy; that policy remains target-owned. |

The catalog is not a promise that every capability is enabled in every installation. The GitHub App must be granted the corresponding permission, and the installation must include the exact target repository.

## Operation names

Common operations include:

| Operation | Purpose |
|---|---|
| `gateway.instance.qualify` | Verify operator-selected Gateway identity, pinned Skill, exact target App installation, and explicit minimum permission grants (GH-022) |
| `rest.installation.repositories.list` | Enumerate only the authenticated personal actor's explicitly public repositories in the verified App installation (GH-023); installation-wide metadata-read token is isolated to this operation |
| `rest.repository.metadata.get` | Read repository metadata |
| `rest.repository.metadata.update` | Update description, homepage URL, complete Topics list, and/or the boolean `is_template` flag; omitted fields are preserved and requested values are read back |
| `rest.labels.list/create/update/delete` | Manage label definitions |
| `rest.tags.list/create/delete` | Manage Git tags |
| `rest.releases.list/create/update/publish/delete` | Manage Releases |
| `rest.releases.asset_upload_from_artifact` | Upload a release asset from a verified target workflow artifact |
| `rest.check_runs.list` | Read check runs and annotations |
| `rest.deployments.list` / `rest.deployment_statuses.list` | Read deployments and statuses |
| `rest.deployments.create` | Create a deployment with explicit auto-merge and required-check settings; verify ref/environment/SHA |
| `rest.deployment_statuses.create` | Create a deployment status; use `inactive` before deleting a deployment |
| `rest.deployments.delete` | Delete only an inactive deployment after environment/SHA precondition checks |
| `rest.deployments.cleanup` | Batch-retire up to 50 explicitly identified terminal deployments; active and unknown states are skipped |
| `rest.environments.list` / `rest.environments.get` | Inspect Environment metadata and visible protection configuration; no secret values |
| `rest.environments.delete` | Delete an unused Environment only after exact config preconditions, workflow/template reference scan, zero Deployment records, explicit destructive confirmations, and absence read-back |
| `rest.refs.delete` | Delete a ref after safety checks |
| `rest.rulesets.list/get/create/update/delete` | Inspect and mutate repository-level rulesets only; mutation requires Administration: write |
| `rest.milestones.list/create/update/delete` | Manage repository milestones; closing is an update with `state: closed` |
| `rest.pull_request.review_comment.create` | Create an inline review comment anchored to current PR diff |
| `rest.pull_requests.update_branch` | Merge the latest base into an open same-repository PR head using expected-head-SHA protection; HTTP 202 is polled and read-back verified |
| `bootstrap.adoption` | Preview: `contract_version`, `operation`, approved `source_commit`, `profile`. Apply adds `destination_base_sha`, Bootstrap `composite_plan_digest` as `plan_digest`, and `idempotency_key`; permissions are `contents:read` for Preview and `contents:write`, `workflows:write`, `issues:write`, `pull_requests:write` for Apply |
| `bootstrap.self_adoption` | Canonical Bootstrap repository only; source is immutable Release SHA `5a970416f0ad503f5f91aca231ab87ec5e30e6cb` (Bootstrap v0.1.0-dev.19) and GitHub Release metadata must report `immutable: true`. Preview: approved `source_commit` and later immutable `candidate_commit`. Apply adds exact `destination_base_sha`, Preview `plan_digest`, and `idempotency_key`; permissions are `contents:read` for Preview and `contents:write`, `issues:write`, `pull_requests:write` for Apply. Manifest-only PR |
| `workflow.dispatch` / `workflow.run.get` / `workflow.run.cancel` | Dispatch and inspect/cancel target workflows |
| `rest.request` | Execute a catalogued REST method/path pair. `PUT /pages` is restricted to `{"build_type":"workflow"}` and requires Pages: write plus Administration: write. `GET/PUT /actions/permissions/workflow` inspect/update only `can_approve_pull_request_reviews`; the PUT preserves `default_workflow_permissions` and verifies read-back, requiring Administration: read/write. `GET /immutable-releases` and bodyless `PUT /immutable-releases` inspect/enable immutable Release enforcement with Administration: read/write |
| `graphql.request` | Execute a bounded repository-bound GraphQL query or reviewed mutation |
| `graphql.projects.list/fields` | Discover Organization-owned Projects v2 and inspect field definitions |
| `graphql.projects.add_item/remove_item/update_field` | Manage Project items and supported typed fields; Organization live acceptance pending |

For exact required and optional parameter names, inspect the corresponding `Operation` entry in `gateway/api_contract.py`. Do not guess parameter names from GitHub REST endpoint documentation.

## Resource scope

| Capability surface | Scope | Authorization boundary |
|---|---|---|
| GH-014 governance rulesets | One repository | Administration: write on the exact target repository installation; trusted Gateway actor; repository rulesets only |
| GH-017 milestones | One repository | Issues: read/write on the exact target repository installation |
| GH-018 Projects v2 | One Organization | Organization Projects: read/write approved for that Organization; the target repository must also be owned by that same Organization and grant required Issues/Pull requests read permissions; organization-owned Projects only |
| Maintainer-only Personal Projects provisioner | One upstream maintainer's personal account | Separate user-authorized PAT workflow; not part of GH-018 and not inherited by a fork |

Repository-scoped permissions do not imply Organization scope. A repository installation cannot silently authorize organization-owned Project operations. Likewise, a personal Project and an Organization Project are different resource owners and must not share acceptance evidence or credential assumptions.

## Permissions and installation

Permission requirements are endpoint-specific and are defined in the executable registry and [permission reference](../reference/gateway/github-app-permissions.md). Tokens are restricted to the exact target repository and minimum permissions for ordinary operations. GH-023 is the only installation-wide metadata:read exception; it filters to the authenticated actor's public personal repositories before any result is emitted. GitHub's approved App installation grant is the upper bound.

Do not grant all optional permissions by default. Enable only the capability groups your users need. Re-approve App installation permissions after changing the App registration.

## Evidence scope

The live evidence currently recorded in the machine-readable catalog was collected against the upstream maintainer's own App and an independent Consumer repository. It proves those specific code paths in that environment; it does not prove that a new fork's App, actor allowlist, Actions settings, or target installations are configured correctly. Every fork must complete the [first safe request](../operator/fork-setup.md#6-run-a-first-safe-request).
