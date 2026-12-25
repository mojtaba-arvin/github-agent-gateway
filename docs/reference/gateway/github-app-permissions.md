# GitHub App permissions and API contract sources

Reviewed: 2026-12-11

This document records the authoritative GitHub sources used by the Gateway's permission catalog and explains how to update the pinned contract. The capability catalog is the operational source of truth for Gateway operations; GitHub documentation is the source of truth for endpoint permissions and API semantics.

## Authoritative GitHub documentation

- [Choosing permissions for a GitHub App](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/choosing-permissions-for-a-github-app): minimum permissions, installation approval when permissions change, REST and GraphQL permission behavior.
- [Permissions required for GitHub Apps](https://docs.github.com/en/rest/authentication/permissions-required-for-github-apps): endpoint-to-permission matrix for REST operations.
- [REST API troubleshooting](https://docs.github.com/en/rest/using-the-rest-api/troubleshooting-the-rest-api): permission diagnostics and the `X-Accepted-GitHub-Permissions` response header.
- [REST API versions](https://docs.github.com/en/rest/about-the-rest-api/api-versions): version header, supported versions, deprecation and breaking-change policy.
- [REST pagination](https://docs.github.com/en/rest/using-the-rest-api/using-pagination-in-the-rest-api): `Link` header semantics, `per_page` limits, and canonical `/repositories/{id}` continuation URLs.
- [GraphQL rate and query limits](https://docs.github.com/en/graphql/overview/rate-limits-and-query-limits-for-the-graphql-api): primary/secondary limits, connection page sizes, node limits and query timeouts.
- [GitHub Actions concurrency](https://docs.github.com/en/actions/concepts/workflows-and-actions/concurrency): pending runs and concurrency-group queue behavior.
- [Update a repository](https://docs.github.com/en/rest/repos/repos#update-a-repository): repository metadata updates and Administration permission.
- [Replace all repository topics](https://docs.github.com/en/rest/repos/repos#replace-all-repository-topics): Topics replacement semantics and Administration permission.
- [List repository Environments](https://docs.github.com/en/rest/deployments/environments#list-environments-for-a-repository) and [Get an Environment](https://docs.github.com/en/rest/deployments/environments#get-an-environment): Environment metadata read permission.
- [Delete an Environment](https://docs.github.com/en/rest/deployments/environments#delete-an-environment): Administration: write permission; deletion removes the Environment and its protection configuration.
- [Create a review comment for a pull request](https://docs.github.com/en/rest/pulls/comments#create-a-review-comment-for-a-pull-request): line-anchored review comment contract and Pull requests permission.
- [Get repository permissions for a user](https://docs.github.com/en/rest/collaborators/collaborators#get-repository-permissions-for-a-user): effective collaborator role lookup using Metadata: read; the response includes grants inherited from repository, teams, organization, and enterprise.
- [Create or update file contents](https://docs.github.com/en/rest/repos/contents#create-or-update-file-contents): workflow files under `.github/workflows/` require the separate Workflows: write permission in addition to Contents: write.
- [Create a Git reference](https://docs.github.com/en/rest/git/refs#create-a-reference), [Create a tree](https://docs.github.com/en/rest/git/trees#create-a-tree), and [Permissions required for GitHub Apps](https://docs.github.com/en/rest/authentication/permissions-required-for-github-apps): Git Database writes require Contents: write; creating refs that point to trees containing workflow files additionally requires Workflows: write.

## Permission resolution rules

1. A GitHub App installation token cannot exceed the permissions granted to the App installation. When App permissions change, the installation owner must approve the change before the new grant is effective.
2. REST permission requirements are endpoint-specific. Prefer the endpoint reference and `X-Accepted-GitHub-Permissions` over assumptions based on HTTP method or resource name.
3. A REST permission denial commonly appears as HTTP 403; a GraphQL permission failure commonly appears as HTTP 401. A 404 can also mean the token cannot see a resource. Do not treat 401, 403, and 404 as equivalent.
4. Generic REST permissions are derived from the exact method/path descriptor in `gateway/api_contract.py`. Callers cannot request a wider permission set. `PUT /contents/.github/workflows/...` additionally requires `workflows:write`; the resolver adds it only for that exact path prefix. The App installation owner must approve this grant before it is usable. GH-020 `rest.pull_requests.update_branch` also requests `workflows:write` because GitHub rejects branch updates whose merge commit includes workflow-file changes unless the minted installation token carries that permission.
5. Generic GraphQL queries are repository-bound and use an explicit repository-scoped read subset because GitHub does not publish one static permission matrix that can resolve every GraphQL field selection. Mutations are limited to reviewed root fields, require the exact target repository node ID, and derive a root-specific minimum permission; unknown roots and mismatched permission declarations fail closed.
6. GH-005 requires `contents:write`, `administration:read`, `pull_requests:read`, `issues:read`, and `actions:read`: ref deletion mutates Contents, inspects active rulesets/branch metadata, checks open PR head/base references, verifies linked Issue work, and inventories active workflow runs. Issues:read and Actions:read are mandatory fail-closed lifecycle checks.
7. GH-012 metadata reads use `metadata:read`; description, Topics, and the boolean `is_template` flag use `administration:write` for the specific repository. `metadata:write` is not a substitute. The Topics endpoint is `PUT /repos/{owner}/{repo}/topics` and replaces the complete topic set; callers must preserve existing topics when adding/removing one. The `is_template` field is updated only through the typed GH-012 adapter and read back before success.
8. GH-019 Environment list/get and deployment-branch-policy read-back use `actions:read`; Environment create/update and deployment-branch-policy create/delete use `administration:write` plus `actions:read` for read-after-write verification. Create/update accept only typed reviewer, wait-timer, self-review, bypass, deployment-policy, and branch/tag-pattern inputs; update also requires exact `updated_at`, configuration SHA-256, and expected policy-name preconditions. GitHub's deployment-branch-policy creation endpoint accepts `type` (`branch` or `tag`), but its list response exposes only `id` and `name`, so type-level read-back is not available. Deleting an Environment uses `administration:write` and additionally requests `contents:read` and `deployments:read` to scan workflow/template references and ensure no Deployment records remain. It requires exact `updated_at` and configuration digest preconditions plus explicit confirmation that protection rules and Environment secrets/variables will be deleted. Environment secrets/variables are never read or exposed. The separate `Environments` permission is not required for these endpoints; it applies to environment secret/variable APIs, which remain unexposed.
8. GH-016 inline review comment creation uses `pull_requests:write`. The Gateway binds the comment to the current PR head SHA and a changed file's patch, then validates the requested `line` and `side` before posting. A stale `commit_id` is rejected before the write.
9. The Issue Inbox mints an installation token for exactly one target repository and the minimum operation permission subset. A request cannot use that token to address a second repository; generic REST accepts only repository-relative catalogued paths and rejects `/repos/...` paths. Permission grants are capped by the App installation's approved permissions; the Gateway never broadens them automatically.

## Pinned REST API contract

The Gateway currently pins `X-GitHub-Api-Version: 2022-11-28` in `gateway/api_executor.py`. GitHub currently documents `2026-03-10` as a newer supported version and `2022-11-28` as supported through 2028-03-10. The Gateway keeps the existing version pinned until a dedicated compatibility migration updates endpoint fixtures and live acceptance evidence; do not silently change the header.

The API host, version, Accept header, authentication header, and request method are owned by the executor. Callers cannot supply or override them.

## Permission and capability map

| Capability | Minimum permission subset | Notes |
|---|---|---|
| GH-001 Workflow dispatch | Actions: write; Contents: read | Dispatch acceptance is not workflow success. |
| GH-002 Run lookup/cancel | Actions: read; Actions: write for cancel | Every run is resolved under the exact target repository. |
| GH-003 Generic REST | Derived per method/path | Workflow-file writes under `.github/workflows/` additionally require Workflows: write; installation approval is required. |
| GH-004 Generic GraphQL | Explicit repository-scoped read subset | Queries only; no generic mutations. |
| GH-005 Branch deletion | Contents: write; Administration: read; Pull requests: read; Issues: read; Actions: read | Requires caller-supplied expected SHA; GitHub delete-ref is not atomic compare-and-delete. |
| GH-007 Git tag lifecycle | Contents: write; Administration: write for tag names beginning with `v` | Protected release-tag creation requests the existing admin permission scope; ordinary non-`v` tags remain Contents: write only. No bypass actor or ruleset change is introduced. |
| GH-008 Release lifecycle | Contents: write; Actions: read for artifact-backed upload | Artifact upload verifies source run, repository, artifact path, digest and read-back. |
| GH-010 Deployment lifecycle and visibility | Deployments: read; Deployments: write for creation, status transitions, deletion, and batch retirement | Creation requires explicit `auto_merge` and `required_contexts`; deletion requires exact expected environment/SHA and a verified latest `inactive` status. Batch retirement skips active/unknown records. Does not manage Environment protection rules. |
| GH-012 Repository metadata read | Metadata: read | Repository metadata GET only. |
| GH-012 Description and Topics update | Administration: write | Repository-scoped; Topics PUT replaces the full list and is read back. |
| GH-016 PR inline review comment | Pull requests: write | Requires current PR head SHA, changed-file path, valid diff line and side; stale anchors fail closed. |
| GH-013 Governance inspection | Administration: read | Missing/inaccessible ruleset data fails closed. |
| GH-019 Environment list/get and deployment policy read-back | Actions: read | Environment metadata/protection and policy IDs/names only; branch/tag type is not returned by the list endpoint. |
| GH-019 Environment create/update and deployment policy mutation | Actions: read; Administration: write | Typed configuration, stale-state preconditions, exact policy-name reconciliation and read-back; policy type is submitted but not returned by list. |
| GH-019 Environment deletion | Administration: write; Contents: read and Deployments: read for safety preflight | Exact config preconditions, no references/deployments, explicit confirmation; read-back 404. |
| GH-021 Bootstrap Adoption Preview | Contents: read; Issues: read; Pull requests: read | GH-022 qualifies the pinned Gateway App installation and exact target; child planning is read-only. |
| GH-023 Public personal-owner inventory | Metadata: read only; installation-wide token scope is limited to this operation and remains inside the protected Gateway workflow. |
| GH-024 Repository merge settings | Administration: write on the exact target repository; required `allow_auto_merge` and optional `delete_branch_on_merge` booleans are updated only when requested and independently read back. |
| GH-021 Bootstrap Adoption Apply | Contents: write; Workflows: write; Issues: write; Pull requests: write | Git Database blob/tree/commit/ref creation, including the Bootstrap workflow file, plus GraphQL `createIssue` and `createPullRequest`. Workflows: write is required for the workflow-bearing ref update. |
| GH-021 Existing-adopter Template Update Preview | Contents: read | The pinned `template_update_contract.py` planner reads the exact source and destination trees; no target Issue, ref, commit, or PR write occurs. |
| GH-021 Existing-adopter Template Update Apply | Contents: write; Issues: write; Pull requests: write | The pinned Template Update API uses Git Database blob/tree/commit/ref creation and GraphQL `createIssue` / `createPullRequest`; it does not dispatch a target workflow or call the Contents API. The exact permission set is verified by GH-022 and must be confirmed by live App acceptance. |
| GH-021 Existing-adoption PR Preview | Contents: read; Issues: read; Pull requests: read; Administration: read | Reads and binds the exact open PR, tracking Issue, head branch/SHA, current default-branch SHA, merge base, repository merge methods, and active base-branch rulesets. No target writes occur. |
| GH-021 Existing-adoption PR Apply | Contents: write; Issues: read; Pull requests: read; Administration: read | Writes blobs/trees/commit and advances the exact existing PR head with a non-force ref update. It uses a single-parent commit when the destination base is already an ancestor; two-parent commits are permitted only when target rules allow them. Bounded read-after-write reconciliation verifies the branch, PR, linked Issue, commit marker, parent list, base SHA, and planned tree without replaying Apply. |

The machine-readable operation mapping is maintained in `docs/gateway/github-app-capabilities.json` and the executable permission registry in `gateway/api_contract.py`. Keep both synchronized in the same change.

## Endpoint-specific exceptions and API boundaries

- GH-021 uses Git Database `POST /repos/{owner}/{repo}/git/blobs`, `POST /repos/{owner}/{repo}/git/trees`, `POST /repos/{owner}/{repo}/git/commits`, and `POST /repos/{owner}/{repo}/git/refs`; these require Contents: write, and the ref update for a tree containing `.github/workflows/agent-task.yml` additionally requires Workflows: write. Bootstrap's GraphQL `createIssue` and `createPullRequest` mutations require Issues: write and Pull requests: write respectively. Preview/GH-022 only require Contents: read. The protected token-mint action requests this exact set and fails if the installation does not already grant it.
- Repository metadata GET and metadata mutation are not covered by one generic permission: reads use `metadata:read`; description and Topics writes use `administration:write`.
- GH-007 `rest.tags.create` keeps `contents:write` for ordinary tags. For tag names beginning with `v`, the permission resolver additionally requests `administration:write` so the target App token can use an existing `RepositoryRole:admin` tag-creation rule. This is a token-scope selection only: it does not add bypass actors, modify rulesets, or expose a general ruleset mutation path.
- `PUT /repos/{owner}/{repo}/topics` replaces the entire topic collection. It is not an additive operation; read the current set, apply the intended delta, and verify the resulting set. The Gateway's typed metadata operation returns repository metadata and Topics after the write.
- `POST /repos/{owner}/{repo}/pulls/{pull_number}/comments` requires `pull_requests:write`. A new inline comment is anchored by the current `commit_id`, a file in the PR diff, `line`, and `side`. The Gateway rejects a stale commit SHA and lines that are not in the current patch before issuing the write. It returns the created comment ID, anchor metadata, and permalink.
- Ordinary installation tokens are scoped to one repository and cannot exceed the App installation's approved grant. GH-023 is the only explicit exception: an installation-wide `metadata:read` token is used only for `GET /installation/repositories` inside the protected Gateway workflow, filtered in memory, and never exposed. An installation missing any operation permission must fail closed; no automatic permission expansion or retry with a broader token is allowed.
- Generic REST paths are relative to the selected repository. `/repos/...`, absolute URLs, path traversal, unsupported methods, and unregistered endpoint paths are rejected before execution. This prevents a caller from using a repository-scoped token as a cross-repository proxy.
- Environment secret/variable endpoints and approval/protection-rule editing remain unexposed. Environment deletion is a separate, explicit, high-risk operation and never reads secret plaintext.
- Generic GraphQL remains repository-bound and read-only except for explicitly registered, permission-reviewed mutation operations; it is not an arbitrary GraphQL tunnel.
- GitHub's Delete a reference endpoint does not support an atomic expected-SHA conditional. GH-005 performs a preflight SHA comparison, checks branch protection and open PR references, compares changed paths using at most 200 nonrecursive tree reads (8 MB per tree response; 1 MB for other routes), then checks only active workflow statuses with bounded 20-run pages, deletes once, and verifies absence. The external race window is documented as `atomic_sha_guard: false`.
- A 403 is not synonymous with a rate limit: permission denial remains `FORBIDDEN`; secondary/primary rate limiting is classified as `RATE_LIMITED` using provider signals. Rate-limit metadata is returned when available and the operation is not replayed.

## Independent Consumer security E2E evidence

All operations below ran through the protected Gateway Issue Inbox and App-backed Apply workflow against `mojtaba-arvin/resilient-delivery`, independently of the Gateway repository:

- GH-012 metadata read: Issue #360, Apply run [47993680619](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/47993680619), successful read using a single-repository installation token.
- GH-012 Topics update: Issue #361, Apply run [47993768742](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/47993768742), temporary topic added and read back; Issue #363, Apply run [47993872400](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/47993872400), original topic set restored and read back.
- GH-016 inline review comment: Issue #362, Apply run [47993814098](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/47993814098), comment #4836328415 created at line 3 on the exact current PR head; [permalink](https://github.com/mojtaba-arvin/resilient-delivery/pull/126#discussion_r4836328415).
- Stale review anchor: Issue #364, Apply run [47993882629](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/47993882629), rejected because the supplied commit SHA was not the current PR head; no comment was created.
- Duplicate request replay: Issue #369, Apply run [47994142721](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/47994142721), rejected at duplicate-ID validation before the App token mint step.
- Cross-repository path attempt: Issue #366, Preview run [47994002309](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/47994002309), rejected because `/repos/...` is not a canonical repository-relative path; Apply was not dispatched and no App token was minted.
- Disposable Consumer branch cleanup: Issue #365, Apply run [47993929719](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/47993929719), exact expected-SHA branch deletion succeeded after the temporary PR was closed. The branch now returns 404.

The temporary Consumer PR #126 was closed after comment verification. Its test branch was deleted through GH-005; no Consumer source change was merged. The original Topics list was restored exactly.

## Gateway Issue Inbox control-plane identity

The Issue Inbox uses the Gateway App installation as its explicit API identity for Gateway-repository operations. This is separate from the exact-target App installation token used for the requested operation.

| Token | Repository scope | Minimum permissions | Purpose |
|---|---|---|---|
| Gateway control-plane token | The Gateway repository only | Metadata: read; Issues: write; Actions: write | Read and update source Issues/comments, queue records and labels, publish terminal results, and dispatch/delete privacy-cleanup runs |
| Target operation token | The exact validated target repository only | Metadata: read plus only the permissions derived for the registered operation | Execute the requested target operation |
| GH-023 installation inventory token | Installation-wide, protected workflow only | Metadata: read | The narrowly scoped `GET /installation/repositories` exception; never published or passed to a target |

The Gateway control-plane token is minted independently in Preview, Apply, queue discovery, and privacy cleanup with `actions/create-github-app-token`, using `GATEWAY_APP_ID` and `GATEWAY_APP_PRIVATE_KEY`. It is explicitly restricted to `github-agent-gateway`; it must never be reused as the target operation token. The target token remains separately scoped to the exact target repository.

The Gateway App must therefore be installed on the Gateway repository itself and its installation grant must already include the control-plane permissions above. A missing grant or failed token mint is a hard failure: do not fall back to `GITHUB_TOKEN`, widen permissions automatically, or reuse a target-scoped token. GitHub Actions' automatically supplied `GITHUB_TOKEN` remains available for runner context and checkout's read-only access, but is not the Inbox API credential.

App-authored Issue comments and workflow dispatches are intentional. The Inbox retains explicit event filters, request-digest/actor revalidation, request-ID and idempotency checks, per-request concurrency, and serial queue execution to prevent duplicate work. Any new event trigger must be reviewed before it is added to this control-plane path.

## Other Gateway-owned workflow credentials

The same no-fallback rule applies to Gateway-owned workflows outside the Issue Inbox:

| Workflow surface | Gateway App token scope | Purpose |
|---|---|---|
| Privacy scrub | Gateway repository; Metadata: read, Issues: write, Actions: write | Authenticate the trusted cleanup manifest, redact Issues/comments, and remove explicitly named workflow runs/logs |
| Protected control-plane Preview | Gateway repository; Issues: read, Actions: write | Re-fetch the owner request, inspect replay comments, and dispatch the protected Apply workflow |
| Protected control-plane Apply | Gateway repository; Metadata: read, Issues: write | Re-fetch the approved source Issue/comment and publish the sanitized audit record; the privileged operation still mints its separate operation-specific App token |
| One-time obsolete-branch cleanup | Gateway repository; Contents: write, Pull requests: read | Verify the exact closed/unmerged PR and expected branch SHA, then delete and read back the ref |
| OpenStrategist Inbox reporting | Gateway repository; Issues: write | Publish the sanitized ingestion summary; the OpenStrategist destination token remains separate and is used only for the destination PR |

These workflows use explicit actions/create-github-app-token minting and fail closed if the configured installation does not grant the requested subset. Do not copy the Gateway token into a destination repository or reuse a destination-scoped token for Gateway Inbox operations.

GITHUB_TOKEN remains intentional only where it is a target-local workflow credential (for example, the Bootstrap-installed template-update.yml workflow and read-only Task-v1 execution) or a read-only policy-check credential. These exceptions are not substitutes for the Gateway App identity and must not be used for Gateway control-plane writes or workflow dispatches. Review every new github.token, GITHUB_TOKEN, or GH_TOKEN reference by the API operation and resource boundary, not by variable name alone.

## Contract update procedure

1. Start from the official endpoint reference and permission matrix; record the exact HTTP method, path, required permission(s), token types, and any additional permission.
2. Update the typed operation/endpoint descriptor and minimum permission tests.
3. Add security tests for wrong repository, wrong method, path traversal, missing permissions, and bounded request/response behavior.
4. Run the exact-head policy workflow. For permission changes, obtain installation approval before live acceptance.
5. Add live evidence to the capability catalog: source Issue, apply run, target resource/run, exact SHA where relevant, and read-after-write outcome.
6. Update this document and the capability catalog together. Do not mark a capability complete from unit tests alone.
7. For API version changes, review GitHub's breaking-change notes, update fixtures, run all relevant tests, and repeat the live acceptance operations before changing the pinned header.

## Gateway-specific safety invariants

- Installation tokens are scoped to one target repository and are not passed to consumers.
- Permission failures never trigger automatic permission broadening.
- Non-idempotent REST and GraphQL POST/PATCH requests are not automatically replayed.
- Pagination continuation URLs are bound to the exact original endpoint and target repository ID.
- Branch deletion uses a precondition SHA comparison but reports `atomic_sha_guard: false`; GitHub does not expose a conditional delete-ref parameter.
- Ref deletion verification performs bounded GET-only retries for eventual consistency and never replays DELETE.

## Fork and evidence scope

The live E2E records in this document are evidence for the specific maintainer-operated Gateway instance and the named Consumer used during those tests. They are not inherited by a fork and do not prove that another operator's App registration, installation permissions, trusted actor list, or target selection is correct.

A fork operator must create a separate GitHub App, configure `GATEWAY_APP_ID` and `GATEWAY_APP_PRIVATE_KEY` in the fork, update `.github/control-plane-policy.json` with their own trusted actor IDs, install the App on each target repository, and complete the safe metadata-read smoke test. See [Fork setup](../../operator/fork-setup.md).

Do not copy the numeric App ID, private key, actor IDs, or installation settings from the upstream instance. Permission requirements in this document are endpoint-level guidance; GitHub's live App registration and installation grant remain authoritative.



## Effective collaborator permission lookup

The Gateway's read-only generic REST catalog includes `GET /repos/{owner}/{repo}/collaborators/{username}/permission` with only `metadata:read`. GitHub supports GitHub App installation access tokens for this endpoint. It returns the user's calculated effective repository permission, including repository, team, organization, and enterprise grants; it does not require `administration:read`. The Gateway binds the username to the repository-relative path and returns only `permission`, optional `role_name`, and the verified user's `login` and numeric `id`. A missing, malformed, or mismatched response must not be interpreted as an authorization grant. This lookup proves the target user's effective repository role; it does not replace the Gateway requester's own trusted-actor check.


GH-023 is a narrowly scoped exception to the normal single-repository installation token rule: `GET /installation/repositories` requires an installation token and the inventory cannot be obtained with a token scoped to one repository. The protected workflow mints this token only after re-fetching and authenticating the Gateway Issue actor, requests `metadata:read` only, filters to the actor's public personal repositories in memory, and never returns or logs unfiltered inventory data. All non-GH-023 operations continue to use exact single-repository tokens.


### Existing-adoption PR update permissions

The initial-adoption-PR mode reuses the Template Update engine but has a narrower permission set than a normal existing-adopter update. Preview reads the PR and linked tracking Issue to verify the exact identity and merge base. Apply reads the same resources, writes Git objects, and performs a non-force fast-forward ref update on the existing PR branch. It does not call `createIssue`, `createPullRequest`, or mutate PR metadata. Therefore the minimum App grants are `contents:write`, `issues:read`, and `pull_requests:read`; no `issues:write`, `pull_requests:write`, or `workflows:write` is requested. Conflicts or a moved base/head fail closed before the ref update.


## GH-025 — fixed process-pause flag

The Gateway exposes only the repository-scoped `NEW_WORK_PAUSED` boolean through `repository.process_pause.get` and `repository.process_pause.set`:

- Get requires the repository **Actions variables: read** grant (API key: `actions_variables`; UI label: **Variables**) and returns only `exists`, `paused`, and verification metadata.
- Set requires the repository **Actions variables: write** grant (API key: `actions_variables`; UI label: **Variables**), accepts a JSON boolean only, creates or updates the fixed variable, and verifies read-back. Set is high-risk and follows the explicit Gateway request/manual-review path.
- Callers cannot supply a variable name or arbitrary value. There is no variable-list operation, no generic Actions-variable REST access, and no secret read/write capability.

Official API references: [Get a repository variable](https://docs.github.com/en/rest/actions/variables#get-a-repository-variable), [Create a repository variable](https://docs.github.com/en/rest/actions/variables#create-a-repository-variable), and [Update a repository variable](https://docs.github.com/en/rest/actions/variables#update-a-repository-variable).


## Repository Actions execution policies

GitHub currently requires `administration:write` for repository Actions policy list/get as well as create/update. These GET requests are read-only, but the API does not expose an Administration:read permission for these routes. The Gateway therefore uses a repository-scoped installation token with the minimum permission GitHub supports, and it always includes inherited policies in the inventory so organization/enterprise ownership is visible. See the [GitHub REST Actions policies documentation](https://docs.github.com/en/rest/actions/policies).


## GH-027 repository merge-method settings

`rest.repository.merge_settings.update` requires `administration:write` on the exact target repository. It accepts only `allow_merge_commit`, `allow_rebase_merge`, `allow_squash_merge`, and `delete_branch_on_merge`; each supplied field must be a strict boolean and at least one field is required. Omitted settings are preserved. The operation reads the exact repository before mutation and independently verifies every requested field afterward. It does not modify `allow_auto_merge`, which remains isolated to GH-024. App-backed live acceptance is pending.
