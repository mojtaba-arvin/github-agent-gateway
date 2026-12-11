# Architecture and trust boundaries

## Product role

AI agents can interact with GitHub through direct integrations, but those integrations do not always expose every operation a developer needs. GitHub Agent Gateway fills that gap with a self-hostable, GitHub-native execution boundary for a defined set of additional GitHub operations.

Use the direct GitHub integration when it supports the operation and its connected identity is sufficient. Use Gateway when the operation is not exposed directly or when the operator needs the Gateway GitHub App identity, scoped permissions, and request/result audit path.

Gateway is intended for independent developers, open-source maintainers, and builders of AI developer tools. It does not assume an enterprise team, private repositories, or a multi-tenant hosted service.

A Gateway operator runs a fork of this repository, owns a GitHub App, authorizes request actors, and installs that App on selected target repositories. The Gateway centralizes authentication and API execution. It does not centralize each target's product policy, and it does not execute arbitrary code in target repositories.

## Ownership principles

The Gateway instance, its GitHub App, and its target repositories are separate ownership and authorization surfaces. Do not infer one from another.

### 1. Personal-first

- A Personal GitHub account is a fully supported starting point for operating Gateway.
- Essential repository-scoped capabilities must work with a Personal-owned Gateway repository and Personal-owned target repositories.
- Core operations require the Gateway App to be installed on the exact target repository with the minimum required permission grant; they do not require Organization membership or an Organization-owned target.
- Prefer the direct GitHub integration when it already provides the needed operation. Gateway remains an extension, not a mandatory intermediary.

### 2. Organization-optional

- Organization ownership is optional. Do not require operators to create an Organization merely to use Gateway's repository-scoped capabilities.
- Organization-specific capabilities are enabled only when the resource and target satisfy that capability's Organization scope.
- GH-018 is the Organization-only Projects v2 capability. Its Project must be Organization-owned, its target repository must belong to that same Organization, and the Gateway App installation must have the approved Organization Projects permission.
- GH-018 must not constrain ordinary repository operations. Personal repositories and user-owned Projects are not substitutes for GH-018, and a Personal target must not be silently routed to an Organization Project.
- When the target owner and Project owner do not match, fail closed before making the Organization Projects API call.

### 3. No ownership coupling

- The owner of the Gateway repository is not implicitly the owner of any target repository.
- A Gateway instance may operate on Personal-owned or Organization-owned targets when its App installation is authorized for those exact targets. The App installation—not the Gateway repository's owner—determines target access.
- Moving the Gateway repository into an Organization must not require moving Personal-owned targets, changing their ownership, or broadening their permissions.
- Consumer configuration must identify the Gateway instance independently from the target repository. Never derive the target owner from the Gateway owner.
- A Gateway repository transfer is an operator-side deployment change. The operator must re-verify the App installation, Actions variables/secrets, Environments, workflow permissions, actor policy, and request transport after the transfer. Target repositories and their App installation selections remain unchanged unless the operator separately chooses to change them.
- Existing CLI adapters currently accept an owner/name Gateway locator. Transfer compatibility requires either a stable repository-ID resolver or verified GitHub redirect compatibility for the old locator. Do not claim that a transfer is consumer-transparent until an end-to-end transfer acceptance test proves it; this transfer behavior is not yet live-verified.

### Ownership and authorization matrix

| Gateway repository owner | Target repository owner | Core repository-scoped operations | GH-018 |
|---|---|---|---|
| Personal account | Personal account | Supported when the App is installed on the target | Not available |
| Personal account | Organization | Supported when the App installation grants target access | Available only when the Project belongs to that same Organization and the App has its Projects grant |
| Organization | Personal account | Supported only when the App can be installed on and authorized for that Personal target | Not available |
| Organization | Organization | Supported when the App installation grants target access | Available only when the Project and target belong to that same Organization and the App has its Projects grant |

The matrix describes independent ownership surfaces, not automatic access. GitHub App installation eligibility, selected repositories, and approved permissions remain authoritative.

## Components

- **Client / agent:** chooses the direct GitHub integration when sufficient, or submits a Gateway request when additional capabilities or the Gateway App identity are needed.
- **Gateway Issue Inbox:** receives a versioned request Issue in the operator's Gateway fork. This is the current transport; Gateway is not automatically a native ChatGPT tool or MCP server.
- **Preview workflow:** validates the Issue event, actor, request envelope, target, and registered operation; persists the initial queue record before sending a queue wake-up hint.
- **Durable queue worker:** scans open and closed labeled request Issues, validates request identity/digest, admits a bounded FIFO batch of up to five requests with at most one request per target repository, records target-scoped leases tied to its exact Actions run, executes independent targets concurrently while serializing each target, and reconciles terminal results before retry or lease recovery.
- **Queue observability:** records scan duration, API read/write counts, Issue/comment pages, Actions-run lookups, rate-limit responses, and selected-request wait time. Manual-review records are moved to a separate durable label and surfaced in the operator summary; metrics never authorize state transitions.
- **Target workflow observer:** periodically revalidates the Gateway-authored target-run marker and polls the exact target run with a short-lived App token scoped to one target repository and Actions read permission.
- **Apply workflow:** re-fetches and revalidates the exact Issue, rejects duplicate/replayed requests, mints a short-lived installation token, executes the operation, and publishes a sanitized result. It never treats a dispatch as operation success.
- **GitHub App:** the operator's own App identity. It must be installed on each intended target repository with the necessary approved permissions.
- **Target repository:** owns business policy, protected branches, rulesets, deployment rules, and workflow semantics.

## Request lifecycle

1. The authenticated GitHub user opens an Issue in the Gateway fork with the reserved machine-generated title prefix `[Gateway Request]` and body marker `gateway-request:v1`. Human-authored repository Issues follow the separate [Issue title policy](../contributing/issue-title-policy.md).
2. The Issue event triggers the Preview workflow.
3. The workflow derives actor identity from GitHub event data and checks the fork-local `.github/control-plane-policy.json` trusted actor IDs.
4. The request is parsed against the versioned schema and operation registry. The exact target repository and operation parameters are validated.
5. Preview validates the request, adds the `gateway-request` discovery label, and persists the initial `gateway-queue:v1` record on the source Issue. It dispatches the queue workflow only as a wake-up hint; the scheduled scan is the recovery path.
6. The queue worker scans open and closed labeled request Issues, verifies the authenticated actor, exact request digest, target visibility, and retry eligibility, then admits at most five FIFO requests per drain with no duplicate target repository in a batch. Requests for distinct targets execute concurrently (max-parallel 5); the reusable Apply workflow concurrency group serializes all requests for the same target. Each request receives a 40-minute lease covering one Apply timeout, scheduling margin, and recovery margin.
7. The queue workflow invokes the reusable Apply workflow with the immutable request identity. Apply re-fetches the source Issue, checks its open state and author, verifies the body digest and request ID, and rejects duplicate request IDs before token creation.
8. The App token action mints an installation token for exactly one target repository and the smallest operation permission subset.
9. The executor calls only the registered REST endpoint or constrained GraphQL operation. It applies bounded retry rules, error classification, redaction, and operation-specific verification.
10. Gateway writes a sanitized `gateway-result:v1` comment to the original Issue. The next queue scan reconciles that result into the authoritative queue marker, records the result/run references, and removes the discovery label.

Each drain reports sanitized scanned/selected counts and the oldest selected request wait time. A request deferred because its target is already represented in the current batch remains queued for the next drain. A workflow dispatch is only a wake-up hint, not proof of queue admission or operation success. A lease is not proof of failure. Expired leases are reconciled against a matching terminal result and the exact queue run; ambiguous outcomes become `manual_review` and are never blindly replayed.

For an asynchronous target workflow dispatch, Gateway must correlate exactly one run using the target repository, workflow ID/path, request ID, resolved head SHA, and canonical run URL. Apply publishes a separate Gateway-authored `gateway-target-run:v1` marker; the marker and `gateway-target-run` label are distinct from the Gateway queue record. A `dispatched` result means only that the target run was accepted and correlated. The target workflow has its own lifecycle (`target_running`, `target_succeeded`, `target_failed`, `target_cancelled`, `target_unavailable`). Ambiguous dispatch correlation becomes `manual_review`; the observer must use a short-lived target-scoped Actions-read token and must never redispatch because a run is delayed or unavailable. See [ADR-0004](../architecture/decisions/ADR-0004-target-workflow-lifecycle.md).

## Credential custody

The Gateway fork stores `GATEWAY_APP_ID` as a repository Actions variable and `GATEWAY_APP_PRIVATE_KEY` as a repository Actions secret. The private key exists only in the Gateway fork's repository Actions secret and must never be copied into any target repository.

The App private key is used only by Gateway-owned workflows. Short-lived installation tokens are minted for one target repository and used only inside the Apply job. They are not passed to target workflows, agents, artifacts, Issues, or logs.

A target repository needs only the operator's Gateway GitHub App installed on that repository with the required approved permissions. It must not store a Gateway PAT, App private key, JWT, installation token, or any other Gateway credential.

## Public upstream and private-fork boundary

The public upstream Gateway may operate only on repositories whose visibility is verified as `public`. Before request validation proceeds to dispatch, and again in Apply immediately before App token creation, the workflow checks the Gateway installation's own visibility and the target repository's visibility. A public Gateway rejects private, inaccessible, or unverified targets; rejection immediately redacts and closes the public request Issue, deletes its comments, and schedules deletion of the screening workflow run and its logs. GitHub's workflow token cannot permanently delete the Issue object; that requires an administrator-authorized action. It must not publish the target repository name, branch, Issue metadata, or raw request in comments or logs. GitHub makes a public Issue visible immediately on creation, before any workflow can inspect it, so this automated screen is defense-in-depth only: clients must never submit private identifiers or private operational data to the public upstream. Router/provider integrations inherit the same restriction and cannot bypass it.

A private fork is an independently controlled installation. The visibility policy defaults to `auto`: if the Gateway fork itself is private, it may operate on private targets using its own App installation and credentials. The fork operator may set `target_visibility_policy` to `public-only` for a stricter boundary. The public upstream cannot override its public-only rule by setting `any`.

## Authorization boundaries

- The Gateway fork's `trusted_actor_ids` allowlist controls who may submit privileged requests to that Gateway instance.
- The GitHub App installation controls which repositories and permissions the App can access.
- The Gateway operation registry controls which API operations and parameter shapes can be requested.
- Target repository policy controls whether the requested product/engineering action is appropriate.
- GitHub branch protection, rulesets, environments, and repository permissions remain authoritative.

These controls are independent. Being on the actor allowlist does not grant GitHub user permissions; having App access does not bypass target rulesets; and a valid request does not override target policy.

## GitHub Actions and reusable workflow constraint

A `workflow_call` reusable workflow executes in the caller's GitHub context. Its built-in token belongs to the caller, and permissions cannot be elevated through nested reusable workflows. Secrets must be passed by the caller. A secret stored in a Gateway repository does not automatically become available to a caller's workflow.

Therefore a target-side reusable workflow cannot use the Gateway App private key without violating the no-target-secret invariant. The central App-backed path is the Gateway-owned Issue Inbox and Apply workflow.

## API safety boundaries

- No arbitrary external URL, host, redirect, Authorization header, or caller-supplied token.
- No arbitrary shell command or unrestricted network proxy.
- Generic REST accepts only registered repository-relative method/path pairs and endpoint-specific payload keys.
- Generic GraphQL is repository-bound, complexity-bounded, and permits only reviewed mutations.
- Tokens are scoped to one repository and minimum permissions; permission denial never triggers permission broadening.
- Rate-limit responses are distinguished from permission denials; non-idempotent operations are not blindly retried.
- Writes are read back where the operation supports it. An ambiguous remote mutation must be inspected before retry.
- GH-005 ref deletion cannot be atomic against an external concurrent ref update; see the capability catalog.

## Source of truth

The executable registry in `gateway/api_contract.py` defines operation names, required/optional parameters, risk flags, and permission requirements. Schemas define the request/result envelope. The machine-readable capability catalog records implementation and evidence status. Documentation must not claim a capability beyond those sources and its acceptance evidence.
