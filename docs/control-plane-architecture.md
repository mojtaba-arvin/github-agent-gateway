# Gateway App control plane

## Purpose

The Gateway App is the privileged GitHub identity for cross-repository API execution. The `gateway_app_private_key` is stored only in `mojtaba-arvin/github-agent-gateway`, in its protected `github-admin` Environment. This repository is the only place where the App private key is stored and used. Target repositories install the App but do not store any Gateway credentials.

The Gateway is a transport/security boundary, not a project-policy service. The target repository owns its workflow policy and product rules; Gateway validates request protocol, authenticated actor, target identity, App installation, endpoint permissions, safe payload shape, replay/idempotency, and API results.

## Required target contract

For every target repository:
- Install the Gateway GitHub App.
- Ensure the App installation includes the repository and has the endpoint permissions required by the requested operation.
- Do not configure any Gateway PAT, private key, JWT, installation token, secret, or Environment variable in the target.
- Keep repository policy in the target repository's own protected branch.

## GitHub reusable workflow limitation

GitHub documents that a reusable workflow executes with the caller's GitHub context and built-in token. Permissions cannot be elevated by nested workflows, and secrets must be explicitly passed by the caller. A Gateway Environment secret does not automatically become a secret in the caller's workflow.

Thus `workflow_call` alone cannot deliver the Gateway App private key to a workflow called by target repository `x` while keeping the key exclusively in Gateway. Passing the key or a long-lived token from `x` would violate the architecture. A reusable workflow may still be used for caller-scoped tasks that rely only on the target's built-in `GITHUB_TOKEN`; it must not be represented as the central App-backed executor.

Issue #132 is a hard architecture gate: prove a GitHub-native ingress that reaches a Gateway-owned workflow without requiring a target secret, or document the capability as unavailable under the reusable-workflow-only constraint. Do not implement an insecure workaround.

## Intended execution model

1. An agent in a target repository formulates a versioned GitHub API request after applying that repository's own policy.
2. The request reaches the Gateway through the ingress proven by #132.
3. Gateway derives the actor from authenticated event context and verifies the target repository ID and App installation membership.
4. Gateway maps the REST endpoint or GraphQL operation to required GitHub App permissions.
5. Gateway mints a short-lived installation token scoped to one target repository and the minimum permissions.
6. Gateway performs the GitHub API operation internally and records a sanitized audit/result.
7. Gateway verifies writes through read-back or verifies asynchronous workflow execution through exact run correlation.
8. No credential is sent back to the target. Only the bounded result and correlation metadata are returned.

## API surfaces

- Generic REST execution: #133.
- Generic GraphQL query/mutation execution: #134.
- Request protocol, audit, replay/idempotency and result lifecycle: #135.
- Reusable client/wrappers and migration: #136.
- Official API capability and App permission catalog: #137.

Prefer generic REST/GraphQL primitives with thin typed wrappers. Do not build a bespoke Gateway executor for each repository or operation. Do not expose arbitrary external URLs, shell commands, or unrestricted HTTP.

## Current state

The existing protected Gateway workflows are narrow fixed-operation executors, not a generic API service. Generic REST/GraphQL and the zero-target-secret ingress are not yet implemented. Existing target-local templates remain transitional and use target-scoped `GITHUB_TOKEN`.
