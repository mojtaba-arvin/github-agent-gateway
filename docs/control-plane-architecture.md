# Gateway App control plane

## Purpose

The Gateway App is the privileged GitHub identity for cross-repository API execution. The Issue Inbox reads `GATEWAY_APP_PRIVATE_KEY` from a repository-level Actions secret and `GATEWAY_APP_ID` from a repository Actions variable in `mojtaba-arvin/github-agent-gateway`. It does not require the `github-admin` Environment. Legacy fixed administrative/Projects workflows may retain an Environment-scoped copy and their own approval gate during migration. Target repositories never store Gateway credentials.

The Gateway is a transport/security boundary, not a project-policy service. The target repository owns its workflow policy and product rules; Gateway validates request protocol, authenticated actor, target identity, App installation, endpoint permissions, safe payload shape, replay/idempotency, and API results.

## Required target contract

For every target repository:
- Install the Gateway GitHub App.
- Ensure the App installation includes the repository and has the endpoint permissions required by the requested operation.
- Do not configure any Gateway PAT, private key, JWT, installation token, secret, or Environment variable in the target.
- Keep repository policy in the target repository's own protected branch.

## GitHub reusable workflow limitation

GitHub documents that a reusable workflow executes with the caller's GitHub context and built-in token. Permissions cannot be elevated by nested workflows, and secrets must be explicitly passed by the caller. A Gateway repository-level or Environment secret does not automatically become a secret in the caller's workflow.

Thus `workflow_call` alone cannot deliver the Gateway App private key to a workflow called by target repository `x` while keeping the key exclusively in Gateway. Passing the key or a long-lived token from `x` would violate the architecture. A reusable workflow may still be used for caller-scoped tasks that rely only on the target's built-in `GITHUB_TOKEN`; it must not be represented as the central App-backed executor.

Issue #132 records the historical ingress architecture decision. The Gateway-owned Issue Inbox is now the selected GitHub-native ingress; do not reintroduce a target-side secret or an external runtime.

## Intended execution model

1. An agent in a target repository formulates a versioned GitHub API request after applying that repository's own policy.
2. The request reaches the Gateway through the Issue Inbox.
3. Gateway derives the actor from authenticated event context and verifies the target repository ID and App installation membership.
4. Gateway maps the REST endpoint or GraphQL operation to required GitHub App permissions.
5. Gateway mints a short-lived installation token scoped to one target repository and the minimum permissions.
6. Gateway performs the GitHub API operation internally and records a sanitized audit/result.
7. Gateway verifies writes through read-back or verifies asynchronous workflow execution through exact run correlation.
8. No credential is sent back to the target. Only the bounded result and correlation metadata are returned.

## API surfaces

The Gateway Issue Inbox exposes only registered REST/GraphQL operations from `gateway/api_contract.py`. The 16 enabled capability groups are defined in `docs/gateway/github-app-capabilities.json`. Actions Secrets/Variables management and Environment inspection are excluded.

Prefer generic REST/GraphQL primitives with thin typed wrappers. Do not build a bespoke Gateway executor for each repository or operation. Do not expose arbitrary external URLs, shell commands, or unrestricted HTTP.

## Current state

The Issue Inbox and central App-backed executor are merged. Policy tests and workflow YAML parsing passed on the merge commit. Live App-backed execution requires `GATEWAY_APP_PRIVATE_KEY` as a Gateway repository Actions secret and `GATEWAY_APP_ID` as a repository Actions variable. Existing target-local templates remain transitional and use target-scoped `GITHUB_TOKEN`.
