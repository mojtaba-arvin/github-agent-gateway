# GitHub Agent Gateway control plane

## Purpose

The owner-installed GitHub App is the privileged identity. The Gateway is the controlled execution boundary that uses that identity for GitHub operations unavailable through ChatGPT's connected GitHub integration. The commands repository distributes skills and bootstrap instructions; it is not a runtime credential store.

Three independent paths must remain explicit:
- Connector-direct API work: use the connected GitHub integration when supported.
- Task-v1: repository-local inspect/test/build only, read-only GITHUB_TOKEN, no App credentials.
- Control plane: fixed administrative operations through the owner's GitHub App, with digest-bound preview, owner approval, minimal installation tokens, and read-back.

The Gateway must never become an arbitrary GitHub API proxy, GraphQL proxy, shell runner, or token broker exposed to the agent.

## Current fixed operations

1. `repository.publish_template_seed`: one-time creation of `mojtaba-arvin/github-project-template` from the allowlisted public-safe payload in a pinned commands commit. The seed target, source repositories, visibility, MIT license, and managed paths are constants, not caller inputs.
2. `repository.update_metadata`: set or clear only the Description and/or replace Topics for `mojtaba-arvin/github-agent-gateway`. This executor is restricted to the Gateway repository.

`repository.create_from_template` is accepted by part of the Python request parser but has no apply executor; it is therefore **not an available operation** and must not be presented as one. The preview/apply workflows currently execute only the seed and Gateway metadata operations.

## Connector-direct operations

Issue label add/remove is already supported by the connected GitHub integration. Keep it connector-direct; a second privileged Gateway label executor would add risk without adding capability.

## Planned privileged operations

- [#77 — Policy-bound workflow dispatch](https://github.com/mojtaba-arvin/github-agent-gateway/issues/77): only target-repository allowlisted workflows and typed inputs.
- [#78 — Guarded branch deletion](https://github.com/mojtaba-arvin/github-agent-gateway/issues/78): one exact unprotected branch SHA, with open-PR/default-branch checks and post-approval revalidation.
- [#79 — Operational Python/PyPI release](https://github.com/mojtaba-arvin/github-agent-gateway/issues/79): finish integration of the existing release validator and workflow template through opt-in Bootstrap.

All other operations fail closed until separately specified, tested, reviewed, and activated. Repository deletion/transfer, existing-repository visibility changes, collaborator/permission changes, secrets, webhooks, rulesets, branch protection, and arbitrary API execution remain out of scope.

## Request envelope

The complete issue body or issue-comment body starts with agent-admin:v1 followed by one strict JSON object. No Markdown fences or extra prose.

Metadata:
    agent-admin:v1
    {"schema_version":1,"request_id":"meta-20261206-000001","operation":"repository.update_metadata","repository":"mojtaba-arvin/example","description":"Example description","topics":["github","automation"]}

Create:
    agent-admin:v1
    {"schema_version":1,"request_id":"create-20261206-000001","operation":"repository.create_from_template","name":"example-project","description":"A new project","visibility":"public","license":"MIT"}

No request accepts a caller-selected URL, HTTP method, endpoint, API version, shell command, token scope, App ID, owner, or installation ID.

## Approval lifecycle

1. Preview accepts only a non-PR Issue/comment from the numeric owner actor ID in protected .github/control-plane-policy.json.
2. Preview validates the strict schema, resolves repository identity from server context, reads current state using the read-only workflow token, and builds a canonical digest binding event ID, actor ID, request ID, operation, resource, exact before/after state, and policy version.
3. Preview publishes a human-readable summary and dispatches apply using its own GITHUB_TOKEN with only actions:write.
4. Apply accepts dispatch only from github-actions[bot] (numeric actor ID 41898282), so the original requester is not the deployment initiator.
5. Seed and metadata apply pause at the dedicated `github-admin` Environment. Configure the owner as a required reviewer, Prevent self-review, and deployment branches restricted to `main`.
6. Only after Environment approval does apply mint a one-repository token with operation-specific permissions. Metadata tokens request Administration:write and Metadata:read only.
7. Apply re-fetches the source Issue/comment, revalidates actor/event/request/digest, re-reads current state, and fails if anything changed.
8. It executes only the fixed operation implementation, revokes the token when supported, reads the result back, and records a sanitized audit comment.

The preview and apply workflows must be protected by the default branch. Never run privileged operations from PR-controlled workflow code.

## Credential handling

The existing Gateway App private key (`GATEWAY_APP_PRIVATE_KEY`) is configured and consumed **only in `mojtaba-arvin/github-agent-gateway`**, as a secret in this repository's protected `github-admin` Environment. It must never be copied into `commands` or any target repository (including target Environment/repository secrets, variables, files, workflow inputs, or scripts), nor exposed in Issues/comments, artifacts, logs, or agent context. The App JWT is created only inside the Gateway workflow. Use the official `actions/create-github-app-token` action pinned to a reviewed full commit SHA. Each short-lived installation token is scoped to one repository and minimum permissions, consumed inside Gateway, and never forwarded to target workflows or agent-controlled code. Do not store installation tokens.

For initial operations, verify Administration:write, Contents:read (template generation), and Contents:write only if a workflow must populate the new seed repository. Do not assume the connected GitHub integration is the owner's App.

## Failure states

Use PREPARED_NOT_APPLIED, PREVIEW_VERIFIED, WAITING_FOR_OWNER_APPROVAL, APPLIED_VERIFIED, PARTIALLY_APPLIED, BLOCKED_APP_NOT_CONFIGURED, BLOCKED_INSTALLATION_SCOPE, BLOCKED_PERMISSION, BLOCKED_APPROVAL, and UNVERIFIED.

If repository creation succeeds but population or verification fails, report the created URL and exact incomplete steps; never silently rerun or overwrite an existing repository.

## Provisioning boundary

Gateway code can be prepared and reviewed without receiving the App private key. The last recorded seed apply attempt stopped before minting any App token because `GATEWAY_APP_ID` was not exposed by the `github-admin` Environment. Activation therefore remains blocked until the owner configures the existing App ID/private key and approval controls through GitHub Settings. Never paste the private key into ChatGPT or commit it. The first successful run must verify App installation identity and requested permission scope before any write.
