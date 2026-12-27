# AI agent guide

## Canonical Gateway lifecycle skill

The authoritative agent-invoked skill for installing, upgrading, auditing, repairing, and verifying Gateway in an explicitly named target repository is [`skills/github-agent-gateway/SKILL.md`](../../skills/github-agent-gateway/SKILL.md). Its install bundle is owned by this repository under `templates/` and is checked by Gateway CI. Consumers do not copy the Skill: `.github/agent-gateway-skill.json` points to the configured Gateway repository, exact Skill path, immutable source SHA, and version. The lock SHA must equal `.github/agent-gateway.json` `gateway_ref`. Do not maintain a second copy of Gateway lifecycle instructions or install assets in a consumer repository.

For an existing Gateway installation, read the consumer lock and load the Skill from its configured repository at the exact pinned SHA before mutating the target. If the lock is inconsistent, perform a read-only audit and do not guess a source. A missing lock is expected during first-time INSTALL: use only the already-loaded, immutable, qualified Skill source and the operator-selected Gateway repository, then create the lock as part of the installation PR. Never infer or silently default the source repository. The upstream link in this document is for source discovery; it is not permission to override an existing consumer pin. It covers target identity, privacy, authorization, governance preflight, immutable source qualification, exact template integrity, normal target PR-based installation, task-v1 acceptance, central privileged API routing, credential custody, troubleshooting, and fail-closed behavior.

The operator documentation remains the operational reference: [User guide](../operator/user-guide.md), [Fork setup](../operator/fork-setup.md), and [Troubleshooting](../operator/troubleshooting.md).

This is the provider-neutral operating contract for agents using a Gateway instance. It applies to ChatGPT, IDE agents, CLI agents, and other clients that can create/read GitHub Issues.

## When Gateway adds value

Use the connected GitHub integration for routine Issue/PR collaboration and ordinary operations when that is the intended identity and path.

For privileged repository administration (such as guarded ref deletion, repository metadata/template flags, rulesets, milestones, Environment lifecycle, and workflow dispatch), inspect the live Gateway capability catalog and exact operation registry before choosing a mutation path. When the exact operation is registered and the target passes Gateway privacy/authorization preflight, use Gateway. Always honor an explicit user request to use Gateway; do not silently substitute a direct connector/API/CLI mutation.

Gateway is not a mandatory intermediary for every GitHub action. Keep routine collaboration direct and use target-local task-v1 only for repository-local inspect/test/build execution. Never use task-v1 for privileged mutations.

Gateway's current request transport is a GitHub Issue Inbox backed by GitHub Actions. It is not automatically a native ChatGPT tool, MCP server, or connector. The client must have an authenticated way to create/read Issues in the operator's Gateway fork, or use the documented CLI adapter.

## Mandatory privacy preflight — before creating a request Issue

This is a hard stop, not an optional recommendation. Perform these checks **before** creating an Issue, drafting its title/body for submission, commenting on the Inbox, or dispatching a request:

1. Identify the exact Gateway instance the operator configured as `GATEWAY_REPOSITORY=owner/repository`. Never silently use the upstream author's repository or fall back to it.
2. Using the authenticated GitHub integration/API (not Gateway), fetch repository metadata for both the Gateway instance and the exact target repository. Read their actual `visibility` values; do not infer visibility from names, URLs, prior requests, App installation, or whether the repository is accessible.
3. Apply the visibility rule:
   - **Public Gateway:** proceed only if the target is positively verified as `public`.
   - **Private Gateway fork:** private targets may be used under that fork's independent operator policy and App installation.
   - **Private, internal, inaccessible, or unknown target with a public Gateway:** stop. Do not create an Issue, comment, preview, placeholder, or dispatch in the public Gateway.
   - **Unknown Gateway visibility:** stop; do not submit until the exact Gateway visibility is verified.
4. For a private target, use an authorized direct GitHub integration when it supports the operation, or the operator's private Gateway fork. If neither is available, explain the blocker without sending the private target identifier or metadata to the public upstream.

**Never rely on the Gateway's automated visibility check, redaction, or log cleanup as permission to submit private requests.** GitHub makes an Issue in a public repository visible immediately upon creation, before any workflow can inspect it. Therefore the agent must enforce this preflight before the first write. Do not include private repository names, branch names, Issue/PR identifiers, or other private operational metadata in any public Gateway Issue title, body, comment, or dispatch input.

- Confirm the target is exactly `owner/repository` and is installed in that Gateway fork's App installation.
- Check the Gateway capability catalog and exact operation in `gateway/api_contract.py`.
- Check target-local policy before any write, deletion, governance change, workflow dispatch, or other consequential operation.
- Confirm the authenticated GitHub actor is listed in the Gateway fork's `.github/control-plane-policy.json` `trusted_actor_ids`.
- Use the minimum operation and parameters necessary.
- Gateway rejects non-canonical branch names before REST `POST /git/refs` and GraphQL `createRef`; use `main` or an allowed issue-linked branch (`type/issue-N`, optionally `-recovery-N`).

## Issue Inbox request rules

Create exactly one Issue in the Gateway fork for each request. For ordinary human-authored Issues in this repository, use the separate [Issue title policy](../contributing/issue-title-policy.md). The `[Gateway Request]` and `[Gateway Protocol]` prefixes are reserved transport exceptions; never replace them with Conventional Commit-style titles.

- Title: `[Gateway Request] <operation> — <owner/repository>` (reserved machine-generated transport format; not a human-authored Conventional Issue Title).
- Body: first line exactly `gateway-request:v1`; next content is the JSON object, not a fenced code block.
- Label: use only the canonical `gateway-request` label. Never apply the legacy `Gateway Request` label; the Inbox reconciler removes legacy variants while preserving unrelated labels.
- Required top-level keys only: `schema_version`, `request_id`, `operation`, `target`, `params`.
- `schema_version` must be `1`.
- `request_id` must be unique and 8–128 characters. Never intentionally reuse it.
- `target.repository` must be the exact destination repository.
- `operation` must match a registered operation exactly.
- `params` must contain only the fields allowed for that operation.
- Do not add `requested_by`, actor identity, URL, host, headers, token, App ID, or private key.
- Do not put credentials, secret values, passwords, private keys, or secret workflow inputs in Issues or comments.

### Minimal read example

```text
gateway-request:v1
{
  "schema_version": 1,
  "request_id": "agent-20261208-read-0001",
  "operation": "rest.repository.metadata.get",
  "target": {
    "repository": "OWNER/REPOSITORY"
  },
  "params": {}
}
```

### Typed write example

```text
gateway-request:v1
{
  "schema_version": 1,
  "request_id": "agent-20261208-label-0001",
  "operation": "rest.labels.create",
  "target": {
    "repository": "OWNER/REPOSITORY"
  },
  "params": {
    "name": "agent-triage",
    "color": "1d76db",
    "description": "Agent triage label"
  }
}
```

For generic REST, `method` and `path` are parameters of the registered `rest.request` operation, not arbitrary top-level fields. The method/path pair, query keys, and body keys must match the endpoint catalog. For GraphQL, use only the constrained `graphql.request` contract and repository binding rules.

### Repository template flag

To enable or disable GitHub's template-repository flag, use the registered `rest.repository.metadata.update` operation with only `{"is_template": true}` or `{"is_template": false}` in `params`. This is a repository-scoped GH-012 Administration:write operation; it preserves Description and Topics and reports success only after read-back. Do not use a generic REST request or target-local privileged workflow for this field.

### Repository-level Auto-merge setting

To enable or disable repository-level merge settings, use the registered `rest.repository.auto_merge.update` operation with required `allow_auto_merge` and optional `delete_branch_on_merge` boolean values in `params`. This GH-024 operation requires Administration:write on the exact target repository, changes only supplied fields, and verifies each by independent read-back. It preserves all unrelated repository settings. It does **not** enable Auto-merge on any individual pull request; each eligible PR requires its own separate Auto-merge action, and GitHub's required checks, reviews, merge method, and branch protections remain authoritative.

### Per-pull-request Auto-merge (GH-029)

To enable GitHub Auto-merge for one exact PR, use `rest.pull_requests.auto_merge.enable` with `pull_number`, the full current `expected_head_sha`, and `merge_method` (`merge`, `squash`, or `rebase`). This operation requires both `contents:write` and `pull_requests:write` on the exact target installation. The PR must be open, unmerged, non-draft, from and into the target repository, have the exact expected head SHA, and have `mergeable=true` and `mergeable_state=blocked` or `unstable` because normal required reviews/checks remain outstanding. A `clean` state is not applicable because the PR can already merge immediately. Repository-level Auto-merge and the selected merge method must already be enabled; the Gateway reads these settings through a fixed GraphQL query bound to the exact target repository node. The Gateway uses a fixed `enablePullRequestAutoMerge` mutation and verifies the exact PR node, state, head SHA, and method by independent read-back. An existing identical Auto-merge method is an idempotent success; a different existing method is rejected. This action never changes repository settings, directly merges a PR, bypasses protections, or updates a PR branch. GitHub still enforces required checks, reviews, and branch protections.

## Result handling

- Do not report success from Issue creation, Preview, or workflow dispatch alone.
- A successful `ok` result closes the request Issue with `completed` after publication. A uniquely correlated `dispatched` result also closes the Gateway delivery receipt with `completed`; this does **not** assert target-workflow success or a product outcome. A downstream consumer may accept a closed source Issue only when `state_reason=completed` and a matching trusted `gateway-result:v1` comment proves the exact request ID, operation, repository, workflow/ref, accepted dispatch mutation, and exact run read-back. A failed/target-failed or unmatched dispatch is not proof of successful delivery. An explicit `cancelled` result may close it with `not_planned`. Execution failures (`error` or failed Apply), partial results, unmatched dispatches, queued work, and unknown outcomes remain open for diagnosis or follow-up. Privacy redaction is a separate cleanup policy and is not an execution outcome.
- Wait for a `gateway-result:v1` comment with the same `request_id`.
- For `status: ok`, inspect returned data and verify the intended target.
- For `status: dispatched` or `already_dispatched`, inspect the correlated target workflow run and its terminal conclusion. A dispatch is not a successful run.
- For `status: dispatched_unmatched`, GitHub accepted the dispatch but Gateway did not observe a correlated run within its bounded lookup window. Keep the Issue open, search the target workflow runs for the exact request ID, verify the ref and head SHA, and inspect the terminal conclusion. Do not redispatch with a new request ID merely because run visibility was delayed.
- For `status: partial`, state that the data is incomplete and use returned pagination metadata if continuation is supported.
- For `status: error`, report the structured failure category; do not infer missing resources from permission-denied responses.
- If the Apply workflow fails after a write may have reached GitHub, inspect the target before retrying. Do not create a new request ID until the prior outcome is understood.
- Once the original requester has reviewed and verified the result, they may comment exactly `/gateway ack`. The Gateway records `gateway-ack:v1`; this is an acknowledgement, not a deletion command.
- Keep ordinary public-target request Issues as the audit record. Privacy exception: the public Gateway immediately redacts and closes private or unverified requests, deletes their comments, and schedules deletion of their screening run records/logs; do not rely on this cleanup to make an initially public Issue safe for private data.

## Repository process-pause flag (GH-025)

Use the dedicated typed operation for the fixed non-secret `NEW_WORK_PAUSED` boolean. Do not use generic REST to list or mutate Actions variables.

Read state:

```json
{
  "schema_version": 1,
  "request_id": "process-pause-read-20261214-01",
  "operation": "repository.process_pause.get",
  "target": { "repository": "OWNER/REPOSITORY" },
  "params": {}
}
```

Set state (high-risk; explicit owner intent and Gateway review required):

```json
{
  "schema_version": 1,
  "request_id": "process-pause-set-20261214-01",
  "operation": "repository.process_pause.set",
  "target": { "repository": "OWNER/REPOSITORY" },
  "params": { "value": true }
}
```

The set operation accepts only a boolean, fixes the variable name internally, and returns a minimized read-back result. Arbitrary variable names/values and all secret operations remain unavailable.

## Security and policy

- Gateway authenticates the Issue author from GitHub's event context; never spoof or include an actor field.
- Gateway checks its fork-local trusted actor list, exact target identity, App installation, registered operation, endpoint permission, payload constraints, and replay protections.
- Target repositories own product policy and branch/release/deployment rules. Gateway does not replace those controls.
- Installation tokens are short-lived, single-repository, minimum-permission credentials used only inside Gateway Actions.
- A target repository never needs a Gateway secret or token.
- Gateway is not a shell, arbitrary HTTP, arbitrary GraphQL, or cross-repository proxy.

## Provider-specific notes

Provider-specific discovery and UI behavior belong in `docs/integrations/<provider>/`. The shared protocol, schemas, operation registry, and security rules remain provider-neutral. See [ChatGPT integration notes](../integrations/chatgpt/README.md) for ChatGPT-specific routing details.


## Consumer-installed routing must be self-contained

The target installation must carry the routing decision into the consumer repository, not rely on an agent loading this upstream Skill in every future conversation. The canonical installer copies `templates/target-agent-gateway.json` to `.github/agent-gateway.json`, with the operator-selected exact Gateway fork recorded in `gateway_repository`; the null template value must be replaced during setup or explicitly left unset with fail-closed behavior.

The installer must add a concise, mandatory pointer to root `AGENTS.md` that directs agents to read `.github/agent-capabilities.md`, `.github/agent-gateway.json`, and `.github/agent-gateway-skill.json` before consequential operations, preserving unrelated instructions. The complete Required operation routing procedure remains in `.github/agent-capabilities.md`; do not duplicate the large routing block in `AGENTS.md`. The canonical document retains the visibility preflight, live registry check, one-Issue submission, correlated result polling, and target read-back instructions.
