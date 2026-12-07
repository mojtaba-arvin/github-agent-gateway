# GitHub Agent Gateway architecture

## Objective

Provide one reusable GitHub-native execution layer for agents working in multiple repositories. The Gateway GitHub App is the privileged identity; the Gateway repository is the only credential custody and execution boundary for App-backed operations.

The `gateway_app_private_key` (`GATEWAY_APP_PRIVATE_KEY`) is stored only in `mojtaba-arvin/github-agent-gateway`. The Issue Inbox reads it from this repository's repository-level Actions secret; it does not require the `github-admin` Environment. Legacy fixed administrative/Projects workflows may still use the existing `github-admin` Environment copy during migration. Keep any retained copies synchronized. It must never be copied into `commands` or any target repository. A target repository must not store any Gateway PAT, App private key, JWT, installation token, or other Gateway secret. Installing the Gateway GitHub App with the necessary approved permissions is the only credential-related target prerequisite.

## Ownership boundaries

### Target repository owns
- Product and engineering policy.
- Which operations are acceptable in that repository.
- Workflow-specific authorization and validation.
- Protected branches, rulesets, deployment policies, and repository governance.
- Local instructions that tell its agent how to formulate a request.

### Gateway owns
- Stable request protocol and schema validation.
- Authenticated actor extraction and target identity verification.
- Verifying the App installation covers the exact destination repository.
- Mapping GitHub API endpoints/GraphQL operations to required App permissions.
- Minting short-lived, repository-scoped installation tokens inside Gateway.
- GitHub API transport, bounded retries, rate-limit handling, redaction, audit, replay/idempotency, and result verification.

Gateway must not duplicate target-specific policy. It must not maintain an allowlist of each target's workflow names or product operations. The target's own workflow/policy decides whether to request an operation; GitHub permissions and repository protection enforce the actual authority.

## GitHub reusable workflow constraint

A `workflow_call` reusable workflow executes in the caller repository context. The `github` context and `GITHUB_TOKEN` belong to the caller. Permissions can only remain the same or be reduced through nested reusable workflows. Secrets are passed by the caller; Gateway repository-level or Environment secrets do not flow automatically from the called workflow's repository.

Therefore, a reusable workflow called from target repository `x` cannot access the Gateway-only App private key unless the caller passes it—which is forbidden by the target-secret invariant. A reusable workflow can still provide caller-scoped operations using the target's built-in `GITHUB_TOKEN`, but it is not the central Gateway App execution path and cannot claim Gateway App permissions.

The selected no-target-secret ingress is the Gateway-owned Issue Inbox: an agent uses its existing authorized GitHub integration to create a versioned request Issue in this repository; a Gateway-owned GitHub Actions workflow validates the authenticated Issue event and dispatches the App-backed executor. No target repository secret, custom ChatGPT Action, MCP server, or external runtime is required.

## Execution paths

1. **Connector direct:** an agent uses its connected GitHub integration for supported API operations.
2. **Target-local task-v1 (legacy):** target repository's Actions workflow validates and runs fixed inspect/test/build scripts with its own read-only `GITHUB_TOKEN`. No Gateway App credentials. Keep read-only.
3. **Target-local repository operations (legacy):** existing label-create/workflow-dispatch/branch-delete templates use target-scoped `GITHUB_TOKEN` permissions. These are compatibility paths, not central App-backed Gateway operations.
4. **Gateway App control plane:** the Issue Inbox executes the registered cross-repository REST/GraphQL operations using the Gateway App. Legacy fixed administrative/Projects workflows remain separately protected during migration.
5. **Gateway Issue Inbox (current):** a provider-neutral request protocol carried through GitHub Issues, with provider-specific instructions maintained under `docs/integrations/<provider>/`.
6. **Generic API engine:** constrained REST and registered GraphQL operations share one transport, permission registry, idempotency ledger, audit trail, and read-after-write verification. Actions Secrets/Variables management and Environment inspection are deliberately excluded.

## Credential lifecycle

1. The target submits a request through the Gateway Issue Inbox.
2. Gateway derives actor identity from authenticated GitHub event context; never trust a body-supplied actor.
3. Gateway resolves and verifies target repository ID and App installation membership.
4. Gateway validates the request against the versioned transport schema and GitHub API contract.
5. Gateway mints an installation token for exactly one target repository, with the narrowest endpoint-required permissions no greater than the App's approved installation grant.
6. Gateway uses the token only inside the Gateway execution job; it is never passed to target workflows or agent-controlled code.
7. Gateway performs safe API execution, handles rate limits, records sanitized audit metadata, and reads back writes when applicable.
8. Token is discarded/revoked where supported. No token is persisted.

## Security and non-goals

- No arbitrary external HTTP URLs, custom hosts, shell execution, or unrestricted network proxy.
- No PAT or App private key in consumer repositories.
- No central business-policy allowlists.
- No bypass of branch protection, rulesets, required checks, environment approvals, or repository permissions.
- No claim of exactly-once execution without an implemented idempotency mechanism.
- No cross-repository code execution in the Gateway.
- No private `commands` repository runtime dependency; commands owns authoring/distribution of skills only.

## Current implementation status

The Issue Inbox and its 16 enabled GitHub App capability groups are merged. Environment inspection and all Actions Secrets/Variables management are intentionally excluded. Exact-head policy CI passed; live App-backed smoke verification still depends on repository-level App credentials. Existing fixed workflows remain transitional until their operations are moved onto the shared executor and verified. Do not describe a capability as available before its exact operation has tests and end-to-end evidence.
