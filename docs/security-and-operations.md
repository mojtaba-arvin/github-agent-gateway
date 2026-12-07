# Security and operations

## Security invariant: no target-side Gateway credentials

A target repository that has the Gateway GitHub App installed must not need to configure any additional Gateway PAT, App private key, JWT, installation token, repository secret, or Environment secret.

The only long-lived Gateway App credential is `GATEWAY_APP_PRIVATE_KEY`, stored as a repository-level Actions secret in this Gateway repository. `GATEWAY_APP_ID` is a repository Actions variable. The Issue Inbox executor does not require an Environment or Required Reviewer. The separate `GATEWAY_PROJECTS_TOKEN`, if retained for the legacy personal user-owned Projects v2 workflow, is isolated in that workflow's dedicated Environment and is not a general GitHub API credential.

Never:
- Copy the App private key or JWT to a target repository.
- Pass an installation token to a target workflow or agent.
- Put credentials in Issue/comment bodies, workflow inputs, artifacts, logs, or repository files.
- Ask an operator to create a per-target PAT as a workaround for reusable-workflow limitations.

## Reusable workflow trust boundary

A GitHub reusable workflow runs in the caller's context. Its GitHub context and built-in token are associated with the caller repository. Permissions can be maintained or reduced, not elevated. Secrets must be passed by the caller; a repository or Environment secret stored in this Gateway repository is not automatically inherited by a caller.

A caller-scoped reusable workflow may use the target's built-in `GITHUB_TOKEN` for operations that token is authorized to perform. It cannot thereby use the Gateway App identity or its broader permissions. The central App-backed execution path requires a separate GitHub-native ingress proven by Issue #132. This constraint is intentional and must remain visible in docs and tests.

## Authorization and destination verification

- Actor identity must come from authenticated GitHub event context, not request JSON.
- Target repository identity must be bound to the authenticated request and verified against GitHub's live repository metadata.
- Before minting a token, verify that the Gateway App installation is installed on the exact target repository.
- Do not assume that installing the App on one repository grants access to all repositories in the account. Respect installation repository selection.
- Token repository scope must be exactly the requested target repository.
- Token permissions must be no broader than the endpoint requires and never exceed the App's approved grant.

## Request safety

- Use a versioned, strict schema; reject unknown or malformed fields where ambiguity could alter authority.
- Fix the GitHub API host and supported API versions. Never accept caller-supplied arbitrary URLs, hosts, redirects, authorization headers, or tokens.
- Validate REST method/path/body combinations and GraphQL document/variable size.
- Bound response size and redact secrets and sensitive values.
- Use retries only when safe for the operation's idempotency semantics.
- Preserve API errors and distinguish authentication, authorization, validation, rate-limit, and transport failures.
- Record request IDs and exact Gateway run IDs; implement replay/idempotency controls before claiming duplicate suppression.

## Target-owned policy

Target policy determines whether the operation is appropriate for the repository. Gateway must not hardcode workflow names or business rules per target. Gateway's checks are transport/security checks and GitHub's actual authorization checks, not a second project-policy engine.

## Legacy workflow paths

Existing task-v1 and repository-operation templates execute in target repositories using target-scoped `GITHUB_TOKEN`. They do not use the Gateway App private key and do not provide the central App-backed capability. Keep task-v1 read-only. Do not add secrets to these templates. Migrate/deprecate through #136 only after consumer inventory and replacement E2E proof.

## Operational evidence

A successful API response is not proof that a dispatched workflow completed. For asynchronous operations, correlate the request ID to the exact target run and verify terminal status. For writes, read back the resulting state when the API supports it. Never claim success based only on request acceptance.

## Failure behavior

Fail closed on unknown destination, missing App installation, insufficient App permission, stale/replayed request, malformed payload, unsupported endpoint, ambiguous GraphQL result, or unverified write. Do not silently downgrade to a broader credential or route through a target secret.
