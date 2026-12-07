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
6. The apply workflow runs in the protected `github-admin` Environment. The apply job verifies that the github-admin Environment has at least one required reviewer before it can mint an App token. When configured, GitHub pauses the job for reviewer approval; if the rule is absent or unreadable, the job fails closed. The apply job re-fetches the Issue, verifies actor and body digest, and rejects duplicate request IDs/replays before creating an App token.
7. `actions/create-github-app-token` mints a short-lived token scoped to exactly one target repository and the minimum permission subset for the selected operation. The token exists only in the Gateway job and is discarded by the action post step.
8. The executor performs a registered REST operation or registered GraphQL document, reads back mutations where supported, and writes a sanitized `gateway-result:v1` comment to the source Issue.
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
| GH-003 | Fixed REST operation registry; no caller-selected path or method |
| GH-004 | Fixed GraphQL document registry; no caller-authored document |
| GH-005 | `rest.refs.delete` |
| GH-006 | `rest.labels.*` |
| GH-007 | `rest.tags.*` |
| GH-008 | `rest.releases.*` |
| GH-009 | `rest.check_runs.list` |
| GH-010 | `rest.deployments.list`, `rest.deployment_statuses.list` |
| GH-011 | `rest.environments.list` |
| GH-012 | `rest.repository.metadata.get`, `rest.repository.metadata.update` |
| GH-013 | `rest.rulesets.list`, `rest.rulesets.get`, `rest.branch_protection.get` |
| GH-014 | `rest.rulesets.create`, `rest.rulesets.update` |
| GH-015 | `rest.actions.secrets.*`, `rest.actions.variables.*` |
| GH-016 | `rest.pull_request.review_comment.create` |
| GH-017 | `rest.milestones.*` |
| GH-018 | `graphql.projects.*` for organization-owned Projects v2 |

The registry is deliberately narrower than GitHub's full REST/GraphQL APIs. It does not accept arbitrary paths, methods, hosts, redirects, authorization headers, or GraphQL documents.

## Safety limits and known constraints

- **Secret values cannot be submitted through this Issue Inbox.** GitHub Issue bodies persist in repository history and are readable by repository users. Therefore `rest.actions.secrets.put` is intentionally not registered. Secret metadata can be listed/read and a secret can be deleted, but create/rotate requires a future non-persistent secure input channel. Never put a secret, token, password, private key, or credential in an Issue body, workflow input, variable, or comment.
- Workflow dispatch inputs must be non-secret strings. The target workflow must declare the reserved `gateway_request_id` (or the explicitly named `request_id_input`) input and include it in `run-name` so Gateway can correlate the exact run.
- GitHub's delete-ref endpoint has no atomic expected-SHA compare-and-delete. Gateway checks the expected SHA twice, uses Contents: write plus Administration: read to inspect protection/rulesets, rejects default/protected branches and branches referenced by open PRs, and reads back deletion; an external push can still race between the last check and delete.
- Tag creation never overwrites an existing tag. Tag deletion is rejected when a GitHub Release references the tag.
- Release asset upload is bounded to 24 KB per request because the Issue transport has a strict body limit.
- Ruleset creation/update requires `enforcement: active`, forbids bypass actors, and permits updates only when existing rules/conditions are preserved and rules are added. Ruleset deletion and weakening are not exposed.
- Pull request inline review comments are Connector-first. Use the Gateway operation only when the exact requested line/comment form is not supported by the live Connector.
- Organization Projects v2 operations require the target repository owner to be the same organization. Personal user-owned Projects remain excluded and retain their separate project-only authorization path.
- All App-backed operations pass through the protected `github-admin` Environment. The Environment approval is required before the private key is exposed to the job; therefore ChatGPT may report `awaiting_gateway_environment_approval` until the owner approves the deployment in GitHub.
- A successful HTTP response is not enough for success. The executor reads back mutable resources where supported and distinguishes workflow dispatch from the target run's terminal conclusion.

## GitHub App permissions

The apply workflow requests only the permission subset resolved from the operation registry, plus `Metadata: read`. The Gateway App registration and installation must grant the requested permissions; the workflow must never broaden permissions automatically after a denial.

The previously recorded grant includes Actions: write, Administration: write, Checks: read, Contents: write, Issues: write, Pull requests: write, and Metadata: read. Actions permission also governs repository Actions variables in the current GitHub App token action input set. The live grant must be rechecked before enabling an operation. The following additions are expected for the complete optional surface:

- Deployments: read
- Environments: read
- Secrets: read/write
- Variables: read/write
- Organization Projects: read/write

If an endpoint rejects the token because a permission is missing, stop and report the exact permission. Do not retry with a broader token. The owner must update the GitHub App registration and approve the installation permission change before retrying.

## Audit and replay behavior

- The source Issue is the durable request envelope and result thread. The apply workflow uses the repository Issues API (not Search API) for duplicate detection.
- The apply workflow serializes executions by request ID.
- The apply job re-fetches and hashes the exact Issue body after Environment approval.
- A completed result comment on the same Issue blocks replay; a repository-wide Issue search rejects duplicate request IDs found on another Issue.
- Mutations use read-before-write/read-after-write or operation-specific deduplication where supported.
- This is not a claim of mathematically exactly-once execution. A crash after a remote mutation but before result-comment publication can leave an ambiguous outcome; inspect the target resource and Gateway run before retrying.
- Audit comments and Actions logs must never contain App credentials or secret plaintext.

## Local verification

Run the standard-library test suite:

```bash
python3 -m unittest discover -s tests -v
```

The policy workflow also parses both Inbox workflow YAML files and runs the contract/security tests. End-to-end availability still depends on the live App installation permissions and the protected `github-admin` Environment.

## Live Inbox smoke-test finding

The ChatGPT Connector successfully created a Gateway Issue; the preview workflow validated the actor and request, dispatched the apply workflow, and wrote its Issue comment. The apply job then failed closed because the live github-admin Environment had no required-reviewer rule. Configure at least one required reviewer under repository Settings → Environments → github-admin before expecting App-backed operations to execute. No App token was minted and no target API mutation occurred in that smoke test.
