# Gateway GitHub App API execution

## Purpose and provider boundary

The Gateway execution core is chatbot-neutral. A client submits a versioned request to the Gateway-owned GitHub Issue Inbox; GitHub Actions validates it and invokes the central GitHub App executor. ChatGPT-specific Connector discovery and Issue-authoring instructions live in `docs/integrations/chatgpt/`.

For ChatGPT Free, the supported transport is the existing GitHub Connector. No Custom GPT Action, MCP server, custom ChatGPT App, target-side credential, external API server, or external runtime is required.

## Request lifecycle

1. The agent checks whether the live GitHub Connector can perform the operation directly with its connected identity. If so, it uses the Connector.
2. Only a missing operation or a concrete central App identity/audit/idempotency requirement is routed through Gateway.
3. The agent creates one Issue in this repository. The title starts with `[Gateway Request]`; the body starts with `gateway-request:v1` and contains the JSON envelope defined by `schemas/gateway-request-v1.schema.json`.
4. `gateway-inbox-preview.yml` is triggered by `issues.opened`. It rejects pull requests, validates the strict operation registry, and authorizes the authenticated Issue author against `.github/control-plane-policy.json`.
5. Preview dispatches `gateway-inbox-apply.yml` with the Issue number, request ID, body digest, and authenticated actor ID.
6. The apply workflow re-fetches the Issue, verifies actor and body digest, and rejects duplicate request IDs/replays before creating an App token. The Gateway App private key is held only as a repository-level Actions secret in this Gateway repository; it is not copied to target repositories or exposed through the Issue transport. The workflow does not require an Environment or blanket Required Reviewer.
7. `actions/create-github-app-token` mints a short-lived token scoped to exactly one target repository and the minimum permission subset for the selected operation. The token exists only in the Gateway job and is discarded by the action post step.
8. The executor performs a permission-resolved REST request from the endpoint catalog or a repository-bound generic GraphQL query/reviewed mutation, reads back mutations where supported, and writes a sanitized `gateway-result:v1` comment to the source Issue.
9. The agent reads Issue comments with the GitHub Connector. A preview comment with submitted_to_gateway_apply means only that the apply workflow was dispatched; it is not evidence that the operation ran or succeeded.

## Request format

The Issue body is:

```text
gateway-request:v1
{
  "schema_version": 1,
  "request_id": "gateway-20261207-0001",
  "operation": "rest.labels.create",
  "target": {
    "repository": "owner/repository"
  },
  "params": {
    "name": "evidence-required",
    "color": "b60205",
    "description": "Requires verifiable acceptance evidence"
  }
}
```

The exact envelope has no `requested_by` field. Gateway derives actor identity from the authenticated GitHub Issue event and verifies it against the central allowlist. Caller-supplied actor identity, API host, URL, method, headers, token, App ID, and private key are not accepted.

Every operation has a strict required/optional parameter set in `gateway/api_contract.py`. The JSON Schema is the outer envelope; Python validators are authoritative for operation-specific fields.

## Registered capability groups

| Capability | Registered operation family |
|---|---|
| GH-001 | `workflow.dispatch` |
| GH-002 | `workflow.run.get`, `workflow.run.cancel` |
| GH-003 | Permission-resolved REST transport over the reviewed endpoint catalog (`rest.request` plus typed compatibility operations) |
| GH-004 | Repository-bound generic GraphQL queries and reviewed mutations (`graphql.request`) |
| GH-005 | `rest.refs.delete` |
| GH-006 | `rest.labels.*` |
| GH-007 | `rest.tags.*` |
| GH-008 | `rest.releases.*` | Artifact-backed upload uses `rest.releases.asset_upload_from_artifact`; the small inline `asset_upload` path remains limited to 24 KB.
| GH-009 | `rest.check_runs.list` |
| GH-010 | `rest.deployments.list`, `rest.deployment_statuses.list` |
| GH-012 | `rest.repository.metadata.get`, `rest.repository.metadata.update` |
| GH-013 | `rest.rulesets.list`, `rest.rulesets.get`, `rest.branch_protection.get` |
| GH-014 | `rest.rulesets.create`, `rest.rulesets.update`, `rest.rulesets.delete` |
| GH-016 | `rest.pull_request.review_comment.create` |
| GH-017 | `rest.milestones.*` |
| GH-018 | `graphql.projects.*` for organization-owned Projects v2 |

The REST transport is not an arbitrary HTTP proxy. The caller may select a method and repository-relative path only when the exact method/path pair exists in the endpoint permission catalog. The current first slice covers Labels, Issues, Releases, Deployments/statuses, Contents read/write, and branch-ref creation. `POST /git/refs` is restricted to `refs/heads/*` with a full commit SHA; tag operations remain on GH-007. Contents writes read back using the exact requested branch (`?ref=`), not the repository default branch. The Gateway derives token permissions from that catalog, validates endpoint-specific body fields, fixes the API host/version and headers, bounds query/body sizes, rejects traversal and credential-like parameters, and reads back writes where the endpoint exposes a safe resource identity. New route support requires a reviewed permission descriptor and tests, but does not require a bespoke executor branch. Generic GraphQL queries and reviewed mutations are repository-bound. Mutations require the exact target repository node ID and a root-specific minimum permission; consumer-specific product policy remains in the consumer, not in Gateway.

For the authoritative permission map and GitHub API source links, see [GitHub App permissions](gateway/github-app-permissions.md).

## Generic GraphQL queries and mutations

`graphql.request` accepts one bounded, named GraphQL query or mutation. Queries must select the exact target repository through `repository(owner: $owner, name: $name)`, and those variables must match `target.repository`. Query roots are limited to that repository and optional `rateLimit`; organization/user roots, node lookups, subscriptions, fragments, introspection, excessive selection depth, and unpaginated `nodes`/`edges` connections are rejected.

Mutations are repository-bound: exactly one reviewed mutation root is accepted, the document must bind `input.repositoryId` to `$repositoryId`, and the executor compares that variable with the live target repository's immutable GitHub node ID before sending the GraphQL POST. Other resource-ID variables are rejected to prevent a repository-scoped token from becoming a cross-resource confused deputy. The Gateway maps each supported mutation root to its exact minimum App permission (`createIssue` → `issues:write`, `createPullRequest` → `pull_requests:write`, `createRef` → `contents:write`) and rejects caller under-declaration, over-declaration, and unreviewed mutation roots. This is a transport permission catalog, not consumer-specific product policy. Mutations are marked high-impact, are never automatically retried, and return the selected mutation response. A caller that needs persistence evidence must issue an explicit read-after-write query; the Gateway does not claim that a successful GraphQL response is a generic read-back.

For both operation types, documents are capped at 1,600 lexical tokens and selection depth 12. Read queries additionally allow at most three paginated connections and a conservative estimated fan-out of 5,000 nodes; GitHub's returned query cost and rate-limit errors remain authoritative. The Gateway does not interpret repository-specific product policy. Consumers enforce their own policy locally before submission; see the executable example in `examples/consumer_policy.py`. Partial data and sanitized GraphQL errors are returned with a distinct `partial` status. GraphQL POSTs are not retried and permissions are never broadened after a denial.

### Cursor pagination and rate limits

A read query may include a `pagination` descriptor with `connection_path`, `after_variable`, `first_variable`, and `max_pages` (1–10). The document must use the named `first`/`after` variables and select `pageInfo { hasNextPage endCursor }` at the declared repository connection. The executor fetches pages sequentially, retains each page, and returns `pagination.complete`, `page_count`, and `next_cursor`. Repeated/missing cursors fail closed. If `max_pages` or the 4 MB accumulated-result limit is reached while more data remains, the result is `partial` and includes the continuation cursor; it never reports an incomplete collection as complete.

Each page includes available `X-RateLimit-*` and `Retry-After` response headers. HTTP 403 permission denials are reported as `FORBIDDEN`; primary/secondary rate limits (HTTP 429 or rate-limit headers/body) are reported as `RATE_LIMITED` with available retry/reset metadata. GraphQL POSTs are never automatically retried, including after rate-limit or ambiguous transport responses.

## Large Release Asset uploads

For assets larger than the 24 KB Issue transport limit, use `rest.releases.asset_upload_from_artifact`. The request carries only a successful target workflow run ID, artifact name, relative file path, release ID, content type, asset name, and expected SHA-256. It never carries the binary, an external URL, or credentials.

The Gateway verifies that the run belongs to the exact requested repository and completed successfully; the artifact name resolves uniquely, is unexpired, and is no larger than 100 MB compressed. The runner downloads it with the same single-repository App token (`Actions: read`, `Contents: write`), rejects unsafe paths/symlinks and files larger than 100 MB, checks SHA-256, uploads to the fixed GitHub Release endpoint, and reads back the Release asset metadata. A remote digest is compared when GitHub returns one; otherwise the result explicitly reports that only size/name read-back was available. Temporary extraction files are removed automatically.

## Safety limits and known constraints

- **Actions Secrets and Variables management is out of scope.** No secret or variable list/read/create/update/rotate/delete operation is registered. This intentionally avoids credential lifecycle administration through a persistent Issue transport. Never put a secret, token, password, private key, or credential in an Issue body, workflow input, variable, or comment.
- Workflow dispatch inputs must be non-secret strings. The target workflow must declare the reserved `gateway_request_id` (or the explicitly named `request_id_input`) input and include it in `run-name` so Gateway can correlate the exact run.
- GitHub's delete-ref endpoint has no atomic expected-SHA compare-and-delete parameter. The request therefore takes only the branch ref. Gateway checks the default branch, the branch metadata `protected` flag, active rulesets, and open PR references, records the observed SHA, deletes, and verifies absence. It does not require the detailed branch-protection configuration endpoint merely to determine the protected boolean. A concurrent push can still race between preflight and deletion; this limitation is explicit.
- Tag creation never overwrites an existing tag. Tag deletion is rejected when a GitHub Release references the tag.
- Inline Release assets submitted through the Issue Inbox are limited to 24 KB. Larger assets use `rest.releases.asset_upload_from_artifact`; live end-to-end acceptance must still verify a same-repository successful artifact, SHA-256, upload, and Release read-back.
- Ruleset creation, update, and deletion are supported. Updates use the explicitly requested configuration and may remove rules or reduce enforcement; these are high-impact mutations and must be explicitly requested and authorized. GitHub's own repository protections and permission checks remain authoritative.
- Pull request inline review comments are Connector-first. Use the Gateway operation only when the exact requested line/comment form is not supported by the live Connector.
- Organization Projects v2 operations require the target repository owner to be the same organization. Personal user-owned Projects remain excluded and retain their separate project-only authorization path.
- The apply workflow does not depend on a GitHub Environment or Required Reviewer. Store `GATEWAY_APP_PRIVATE_KEY` only as a repository Actions secret in this Gateway repository and `GATEWAY_APP_ID` as a repository variable. Restrict write access to this repository and protect the workflow source; target repositories receive only short-lived, repository-scoped App tokens during execution.
- High-impact operations are flagged as requiring explicit intent. The Gateway accepts only dedicated request Issues from allowlisted authenticated actors and revalidates the exact Issue body digest before execution; the Issue itself is the durable authorization record, not a blanket Environment reviewer. A successful HTTP response is not enough for success. The executor reads back mutable resources where supported and distinguishes workflow dispatch from the target run's terminal conclusion.

## GitHub App permissions

The apply workflow requests only the permission subset resolved from the operation registry, plus `Metadata: read`. Safe branch deletion requires Contents: write, Administration: read, and Pull requests: read because its preflight must inspect branch metadata, active rulesets, and open PR references. It also requires an explicit `expected_sha` and compares it before and immediately before deletion. This is a precondition guard, not an atomic compare-and-delete: GitHub's delete-ref endpoint does not expose a conditional SHA parameter, so a narrow time-of-check/time-of-use race remains. After DELETE, the Gateway performs up to four GET-only absence checks at 500 ms intervals to tolerate GitHub's short-lived stale ref reads; it never replays the destructive DELETE. The Gateway App registration and installation must grant the requested permissions; the workflow must never broaden permissions automatically after a denial.

The App installation must grant only the permissions required by enabled operations. Actions Secrets/Variables and Environments permissions are not requested by the Issue Inbox executor. The live grant must be rechecked before enabling an operation. Live acceptance on 2026-12-08 verified `Deployments: read` for both deployment listing and deployment-status listing (Issues #236 and #238). Organization Projects: read/write remains an optional permission for the separate Projects v2 adapter.

If an endpoint rejects the token because a permission is missing, stop and report the exact permission. Do not retry with a broader token. The owner must update the GitHub App registration and approve the installation permission change before retrying.

## Audit and replay behavior

- The source Issue is the durable request envelope and result thread. The apply workflow uses the repository Issues API (not Search API) for duplicate detection.
- The apply workflow serializes executions by request ID.
- The apply job re-fetches and hashes the exact Issue body immediately before App token creation.
- A completed result comment on the same Issue blocks replay; a repository-wide Issue search rejects duplicate request IDs found on another Issue.
- Mutations use read-before-write/read-after-write or operation-specific deduplication where supported.
- This is not a claim of mathematically exactly-once execution. A crash after a remote mutation but before result-comment publication can leave an ambiguous outcome; inspect the target resource and Gateway run before retrying.
- Audit comments and Actions logs must never contain App credentials or secret plaintext.

## Local verification

Run the standard-library test suite:

```bash
python3 -m unittest discover -s tests -v
```

The policy workflow also parses both Inbox workflow YAML files and runs the contract/security tests. End-to-end availability still depends on the live App installation permissions and the Gateway repository-level App credentials.

## Live Inbox smoke-test finding

The earlier smoke test validated Connector-to-Issue submission, actor/schema validation, workflow dispatch, and preview-comment publication. Its apply run failed because the previous design required a `github-admin` Environment with a Required Reviewer. This revision removes that blanket gate; re-run the smoke test after merging and ensure the Gateway repository-level `GATEWAY_APP_PRIVATE_KEY` secret and `GATEWAY_APP_ID` variable are configured.
