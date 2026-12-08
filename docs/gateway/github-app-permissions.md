# GitHub App permissions and API contract sources

Reviewed: 2026-12-08

This document records the authoritative GitHub sources used by the Gateway's permission catalog and explains how to update the pinned contract. The capability catalog is the operational source of truth for Gateway operations; GitHub documentation is the source of truth for endpoint permissions and API semantics.

## Authoritative GitHub documentation

- [Choosing permissions for a GitHub App](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/choosing-permissions-for-a-github-app): minimum permissions, installation approval when permissions change, REST and GraphQL permission behavior.
- [Permissions required for GitHub Apps](https://docs.github.com/en/rest/authentication/permissions-required-for-github-apps): endpoint-to-permission matrix for REST operations.
- [REST API troubleshooting](https://docs.github.com/en/rest/using-the-rest-api/troubleshooting-the-rest-api): permission diagnostics and the `X-Accepted-GitHub-Permissions` response header.
- [REST API versions](https://docs.github.com/en/rest/about-the-rest-api/api-versions): version header, supported versions, deprecation and breaking-change policy.
- [REST pagination](https://docs.github.com/en/rest/using-the-rest-api/using-pagination-in-the-rest-api): `Link` header semantics, `per_page` limits, and canonical `/repositories/{id}` continuation URLs.
- [GraphQL rate and query limits](https://docs.github.com/en/graphql/overview/rate-limits-and-query-limits-for-the-graphql-api): primary/secondary limits, connection page sizes, node limits and query timeouts.
- [GitHub Actions concurrency](https://docs.github.com/en/actions/concepts/workflows-and-actions/concurrency): pending runs and concurrency-group queue behavior.

## Permission resolution rules

1. A GitHub App installation token cannot exceed the permissions granted to the App installation. When App permissions change, the installation owner must approve the change before the new grant is effective.
2. REST permission requirements are endpoint-specific. Prefer the endpoint reference and `X-Accepted-GitHub-Permissions` over assumptions based on HTTP method or resource name.
3. A REST permission denial commonly appears as HTTP 403; a GraphQL permission failure commonly appears as HTTP 401. A 404 can also mean the token cannot see a resource. Do not treat 401, 403, and 404 as equivalent.
4. Generic REST permissions are derived from the exact method/path descriptor in `gateway/api_contract.py`. Callers cannot request a wider permission set.
5. Generic GraphQL is repository-bound and read-only. The caller declares a repository-scoped read subset because GitHub does not publish one static permission matrix that can resolve every GraphQL field selection. Mutations remain disabled until a consumer policy can bind document, target resource, and permissions.
6. GH-005 requires `contents:write`, `administration:read`, and `pull_requests:read`: ref deletion mutates Contents, inspects active rulesets/branch metadata, and checks open PR head/base references.

## Pinned REST API contract

The Gateway currently pins `X-GitHub-Api-Version: 2022-11-28` in `gateway/api_executor.py`. GitHub currently documents `2026-03-10` as a newer supported version and `2022-11-28` as supported through 2028-03-10. The Gateway keeps the existing version pinned until a dedicated compatibility migration updates endpoint fixtures and live acceptance evidence; do not silently change the header.

The API host, version, Accept header, authentication header, and request method are owned by the executor. Callers cannot supply or override them.

## Permission and capability map

| Capability | Minimum permission subset | Notes |
|---|---|---|
| GH-001 Workflow dispatch | Actions: write; Contents: read | Dispatch acceptance is not workflow success. |
| GH-002 Run lookup/cancel | Actions: read; Actions: write for cancel | Every run is resolved under the exact target repository. |
| GH-003 Generic REST | Derived per method/path | Initial catalog includes Labels, Issues, Releases, Deployments/statuses, and Contents routes. |
| GH-004 Generic GraphQL | Explicit repository-scoped read subset | Queries only; no generic mutations. |
| GH-005 Branch deletion | Contents: write; Administration: read; Pull requests: read | Requires caller-supplied expected SHA; GitHub delete-ref is not atomic compare-and-delete. |
| GH-008 Release lifecycle | Contents: write; Actions: read for artifact-backed upload | Artifact upload verifies source run, repository, artifact path, digest and read-back. |
| GH-010 Deployment visibility | Deployments: read | Read-only. |
| GH-013 Governance inspection | Administration: read | Missing/inaccessible ruleset data fails closed. |

The machine-readable operation mapping is maintained in `docs/gateway/github-app-capabilities.json` and the executable permission registry in `gateway/api_contract.py`. Keep both synchronized in the same change.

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
