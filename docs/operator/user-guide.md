# User guide

This guide explains how to use a running Gateway instance. Replace `YOUR_OWNER/github-agent-gateway` with the full name of the Gateway fork operated by you or your team.

## Is Gateway the right path?

Use the connected GitHub integration for routine Issue/PR collaboration and ordinary operations when that is the intended identity and path.

Use Gateway for privileged repository administration when the exact operation is registered and the target passes Gateway privacy/authorization preflight. Always honor an explicit request to use Gateway; do not silently substitute a direct connector/API/CLI mutation. Gateway also provides the repository-local read-only task-v1 integration, which is installed and maintained through the [canonical Gateway lifecycle skill](../../skills/github-agent-gateway/SKILL.md).

Gateway is a reusable execution layer for approved GitHub operations—not a general HTTP proxy, shell runner, CI replacement, or project-policy engine. It accepts only operations registered in `gateway/api_contract.py`, with strict operation-specific parameters.

The current interface is a GitHub Issue Inbox backed by GitHub Actions. It is not a direct ChatGPT tool or native MCP endpoint. Your agent/client needs an authenticated way to create and read Issues in your Gateway fork, or you can use the documented CLI adapter.

## Request lifecycle

1. Confirm the target repository is included in your Gateway App installation.
2. Confirm your GitHub account is in the Gateway fork's `.github/control-plane-policy.json` `trusted_actor_ids` list.
3. Choose an operation from the [capability catalog](../product/capabilities.md).
4. Create exactly one Issue in the Gateway fork.
5. Set the title to `[Gateway Request] <operation> — <owner/repository>`; this is a reserved machine-generated transport title, not a Conventional Issue Title.
6. Start the Issue body with the literal marker `gateway-request:v1` on its own line. Put the JSON object immediately after it; do not wrap the JSON in Markdown fences.
7. Use only the canonical `gateway-request` label. Do not apply the legacy `Gateway Request` label; successful Inbox admission reconciles labels and preserves unrelated classifications.
7. Read the preview and final result comments. The Gateway Issue closes when the Gateway operation reaches a durably published disposition: confirmed success/dispatch closes as `completed`; deterministic rejection or an unresolved outcome closes as `not_planned`. An unresolved outcome is preserved under `gateway-result-unconfirmed`, never as an open task. Target execution and remediation remain in the target repository. Privacy redaction is handled separately and is not an execution-failure status.

The Issue body is persistent GitHub content. Never include secrets, tokens, passwords, private keys, authorization headers, secret workflow inputs, or other credentials. For ordinary human-authored project Issues in the Gateway repository, follow the [Issue title policy](../contributing/issue-title-policy.md); do not change the reserved Gateway request title format.

## Queue recovery modes

The Gateway Inbox queue workflow supports four operator-selected scan modes. active_queue performs normal due-request admission and Apply dispatch. manual_review is retained only to migrate legacy open review records; new unresolved requests are closed receipts, not an open index. terminal_recovery inspects closed queue records and verifies result comments against the exact Actions run before updating terminal markers or retiring labels; it never dispatches Apply. all is the full recovery and stale-label sweep and can admit due work, so reserve it for explicit full-recovery operations. The manual-review and terminal-recovery modes return an empty Apply batch.

Active queue scans lease a bounded batch and dispatch each Apply request as an independent workflow_dispatch run. The queue-drain workflow waits only for GitHub to accept each child dispatch; it does not wait for child Apply execution to finish. Each child Apply retains the exact request/digest/actor/target checks, pinned Gateway SHA, durable lease, and target-scoped concurrency group. This lets the next serialized scan admit other target repositories while earlier child workflows run, without admitting a second active request for the same target.

The target-lifecycle observer is also dispatched from the short continuation job rather than as a separate job inside the serialized queue workflow. A successful workflow-dispatch response is not proof that the operation succeeded: read the child Apply result comment and verify the target state before reporting completion. Failed dispatches and expired child leases remain subject to the scheduled recovery path.

## Read-only queue inventory

The gateway-queue-inventory.yml workflow provides an operator-dispatched, read-only snapshot of Gateway queue and manual-review indexes. It runs with only Contents: read and Issues: read, uses QUEUE_SCAN_MODE=inventory_only, and fails if it schedules a request or records an API write. It reports aggregate status counts and scan metrics without printing Issue numbers, request IDs, or request bodies. It does not lease, dispatch, edit queue markers, change labels, or close Issues. Use it for non-destructive live verification; the scheduled active_queue and operator-requested all workflows remain the recovery and execution paths.

## Request envelope

The Issue Inbox envelope has exactly these top-level fields:

- `schema_version`: integer `1`.
- `request_id`: unique 8–128 character identifier. Use a new value for every distinct request.
- `operation`: exact registered operation name.
- `target.repository`: exact `owner/repository` of the target.
- `params`: operation-specific object.

There is no `requested_by`, actor, token, App ID, URL, host, or Authorization field. The Gateway derives the actor from the authenticated GitHub Issue event and checks its own allowlist.

The Issue Inbox schema is [gateway-request-v1.schema.json](../../schemas/gateway-request-v1.schema.json). The protocol adapter uses the equivalent [Gateway Protocol v1 schema](../../schemas/gateway-protocol-v1.schema.json). The Python operation registry is authoritative for allowed parameter keys and values.

## Example: read repository metadata

Create an Issue in your Gateway fork with this body (replace the target repository and request ID):

```text
gateway-request:v1
{
  "schema_version": 1,
  "request_id": "gateway-20261208-metadata-0001",
  "operation": "rest.repository.metadata.get",
  "target": {
    "repository": "YOUR_OWNER/YOUR_TARGET_REPOSITORY"
  },
  "params": {}
}
```

The App installation must include the target repository and have Metadata: read. Check that the returned repository is exactly the one requested.

## Example: create a repository label

This is a write operation. First confirm that the target repository's own policy permits the change and that the Gateway App installation has Issues: write.

```text
gateway-request:v1
{
  "schema_version": 1,
  "request_id": "gateway-20261208-label-0001",
  "operation": "rest.labels.create",
  "target": {
    "repository": "YOUR_OWNER/YOUR_TARGET_REPOSITORY"
  },
  "params": {
    "name": "agent-triage",
    "color": "1d76db",
    "description": "Issues triaged by an authorized agent"
  }
}
```

Do not reuse a request ID. If execution becomes ambiguous after a remote write, inspect the target repository before submitting a new request.

## Change a repository default branch (GH-026)

Use this high-risk operation only after the requested branch is already present, its history is integrated, and the repository's existing branch protections and required checks are ready. The operation changes only the repository `default_branch` field.

Bind the exact current default branch and the target branch SHA from fresh inspection. The Gateway re-reads both preconditions immediately before the write and independently verifies repository metadata and the target ref afterward.

Example request (replace the target and both branch/SHA values with freshly verified values):

```text
gateway-request:v1
{
  "schema_version": 1,
  "request_id": "gateway-20261216-default-branch-0001",
  "operation": "rest.repository.default_branch.update",
  "target": {
    "repository": "YOUR_OWNER/YOUR_REPOSITORY"
  },
  "params": {
    "expected_current_default_branch": "current-default",
    "default_branch": "main",
    "expected_target_sha": "0123456789abcdef0123456789abcdef01234567"
  }
}
```

The operation requires `administration:write`, a trusted authenticated actor, and the normal Gateway Issue Inbox. A stale current default or target SHA fails closed without mutation. It never changes branch refs, protections, rulesets, visibility, or other repository settings. Do not use a PAT or direct API fallback.

## Delete an obsolete branch (GH-005)

Branch deletion is an evidence-based lifecycle decision, not a per-branch approval ritual. When the user has authorized roadmap/branch-lifecycle execution and deletion of branches whose useful content is integrated, recoverable, or obsolete, the agent must decide whether to merge/reconcile or delete from live repository evidence. Do not ask the user to repeat the authorization or re-acknowledge the non-atomic delete-ref limitation for each branch.

Before submitting a request, inspect the exact target branch and default branch, open Issues and PRs, branch protection and active rulesets, recent/active workflow runs, and the complete bounded tree comparison. Every child request must include:

- `ref`: exact branch ref under `heads/`.
- `expected_sha`: exact 40-character branch commit SHA.
- `expected_default_branch_sha`: exact full SHA of the target repository's default branch at review time.
- `lifecycle_disposition`: `DELETE` when no unique useful content remains; `DISCARD` only when unique paths are demonstrably obsolete or recoverable and the standing authorization covers retiring them.
- `lifecycle_evidence`: bounded review note identifying the exact branch name and expected SHA and explaining why the useful content is integrated, recoverable, or obsolete.
- `confirm_no_linked_issue_work: true`: agent attestation after the complete live Issue/PR/workflow dependency scans; it is not a request for another user confirmation.
- For `lifecycle_disposition=DISCARD`, `confirm_unique_content_discard=true`: evidence-backed agent attestation under the user's standing authorization. The result enumerates discarded paths.
- For a superseded branch whose changes were replayed into a separate merged PR, provide `replacement_pr_number` and name that exact `PR #N` in `lifecycle_evidence`; Gateway verifies the merged PR's reachability and exact type/mode/blob SHA for every branch-specific changed path. For unique tree content not proven preserved, `DELETE` requires the paired `archive_tag` and `expected_archive_tag_sha` proof. Never combine archive proof with DISCARD.
- For a branch whose useful content is held by an **open replacement PR**, use `lifecycle_disposition=DELETE` and provide all three exact fields: `replacement_pr_number`, `replacement_pr_branch`, and `replacement_pr_head_sha`. Name the PR number, branch, and full head SHA in `lifecycle_evidence`. Gateway verifies that the replacement PR is still open, belongs to this exact repository, targets its current default branch, remains at the supplied head SHA, and contains every branch-specific changed path with identical type, mode, and blob SHA. The terminal result reports `transferred_to_open_pr=true`, `unique_content_discarded=false`, and the replacement PR path evidence; this is a transfer to an open PR, **not** a merge to the default branch. Do not use `DISCARD` for transferred work: `DISCARD` means intentionally losing unique content.

The Gateway independently verifies the complete branch inventory, exact branch and default-branch SHAs, branch protection and active rulesets, open PR inventory, comparison against the default branch, open-Issue references to the branch/SHA, and active Actions workflows. It requires complete bounded commit and changed-file inventories. The active Gateway request Issue is excluded from dependency matches; every other open Issue that references the branch or SHA blocks deletion. For unique branch commits, the Gateway compares only changed paths through bounded nonrecursive Git-tree lookups (maximum 200 tree reads, with an 8 MB cap per nonrecursive tree response); all other API responses and recursive tree reads retain the 1 MB cap. Active workflow inventory is server-filtered to the five active statuses (`queued`, `in_progress`, `waiting`, `pending`, `requested`) with at most 20 runs per status page. A history-only disposition is permitted only when every changed path has the same object type, mode, and SHA on the default branch. Any unique changed path without a valid preservation/disposition path, malformed/truncated/over-budget tree, incomplete inventory, dependency, active workflow, or changed SHA blocks deletion. The default-branch SHA and branch SHA are re-read immediately before the delete. GitHub does not provide an atomic compare-and-delete, so a small external race window remains and is reported in the result.

Do not infer that unique content is disposable from age, inactivity, branch naming, a matching SHA, or absence of open PRs alone. If useful unique content remains and is not recoverable, preserve it or convert it into a normal PR. If a branch SHA/default SHA changes, evidence is ambiguous, or any safety check fails, stop that branch only and reassess it; do not broaden the batch.

**Batch authorization:** when the protected `owner-branch-lifecycle-authorization:v1` policy covers the authenticated owner and exact target repository, Gateway creates and pins its own internal per-batch authorization; agents must not create a user-authored batch Issue or send batch-authorization fields. The policy acknowledges the non-atomic SHA-preflight/delete limitation once, and each ref still receives an independent live GH-005 preflight and post-delete absence read-back. For targets outside that protected policy, create one `gateway-authorization:v1` Issue authored by the trusted actor, containing the exact target repository, default branch and SHA, each exact `heads/...` ref, expected branch SHA, and `DELETE`/`DISCARD` disposition, plus `non_atomic_sha_preflight_acknowledged: true`. Close the Issue and pin its exact body SHA-256 in each child request using `batch_authorization_issue_number`, `batch_authorization_sha256`, and `batch_authorization_default_branch`. This single authorization covers only the enumerated refs and default SHA; it is not a blanket authorization for other repositories or future refs. The queue independently verifies author identity, closed state, body digest, repository, default branch/SHA, non-atomic acknowledgement, and exact ref/SHA/disposition membership. Do not ask for a separate approval or race acknowledgement for each child request. Each branch remains a separate guarded operation with its own exact SHA, complete lifecycle preflight, and post-delete absence read-back.

Example request parameters (replace every value with the exact inspected target state and include the batch authorization fields for a multi-ref batch):

```json
{
  "ref": "heads/obsolete-branch",
  "expected_sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "expected_default_branch_sha": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "lifecycle_disposition": "DELETE",
  "lifecycle_evidence": "Reviewed obsolete-branch at aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa; all useful changes are integrated or recoverable and no active dependencies remain.",
  "confirm_no_linked_issue_work": true,
  "replacement_pr_number": 630
}
```

## Update a pull request branch (GH-020)

Use `rest.pull_requests.update_branch` when an open pull request's head branch is behind its base branch. This is different from changing the PR's base branch (which only retargets the PR and does not update its head).

The operation requires `pull_requests:write`, `contents:write`, and `workflows:write` on the exact head repository. GitHub requires the workflow permission in addition to the pull-request and contents permissions for this endpoint. The current Gateway implementation supports same-repository PR heads only; fork-head PRs are rejected because the installation token is scoped to one repository.

Supply the exact PR number and the full lowercase 40-character head SHA observed during preflight:

```text
gateway-request:v1
{
  "schema_version": 1,
  "request_id": "gateway-20261209-update-branch-0001",
  "operation": "rest.pull_requests.update_branch",
  "target": {
    "repository": "YOUR_OWNER/YOUR_REPOSITORY"
  },
  "params": {
    "pull_number": 123,
    "expected_head_sha": "0123456789abcdef0123456789abcdef01234567"
  }
}
```

The Gateway re-fetches the PR and rejects closed/merged PRs or a changed head SHA. GitHub's dedicated endpoint returns HTTP 202 when it accepts the update; the Gateway then polls the exact PR and verifies the head has changed and is no longer behind the current base. A pending result is not success and must be inspected before retrying.

**Semantics:** GitHub merges the latest base branch into the PR head. This operation is not a rebase, does not change the PR base, and does not force-push or rewrite the branch ref. GitHub merge conflicts are reported as a rejected update; resolve them through the repository's normal PR workflow.

## Apply an exact-head CI formatter patch (GH-020)

Use rest.pull_requests.apply_artifact_patch only for an existing same-repository mobile PR whose formatter artifact contains dart-format.patch and metadata.txt. The operation requires Actions:read, Checks:read, Contents:write, and Pull requests:read on the exact target installation.

Required parameters bind the PR number, expected head SHA, expected branch, artifact ID, artifact-producing run ID, artifact name, originating formatter run ID, SHA-256 digests for both files, and one explicit workspace prefix. The operation re-fetches the PR and repository, verifies the artifact ID/name/expiry and both file digests, and requires metadata to match the exact PR, branch, head, and originating run. Only existing .dart files beneath the PR-specific apps/mobile-customer/ or apps/mobile-pro/ prefix are accepted; renames, additions, deletions, binary patches, traversal, and malformed diffs are rejected.

The patch is checked and applied in a temporary checkout of the exact PR branch. Immediately before writing, the PR head is re-read. The operation uses an ordinary non-force Git push; it never writes the default branch and never requests a branch-protection bypass. A concurrent update or protected-branch rejection fails closed. The commit records the Gateway request ID, patch digest, metadata digest, and artifact ID. Read-after-write verification polls the PR API for bounded eventual consistency; an ambiguous retry recognizes an existing patch only when the commit's first parent, digest, verified maintainer identity, and changed-path manifest all match, without applying it twice. The result includes the previous/new head SHA, artifact IDs/digests, exact changed-path manifest, read-after-write verification, and check-run terminal or pending evidence.

Example for PR #889 (replace all values only with freshly inspected artifact metadata):

    gateway-request:v1
    {
      "schema_version": 1,
      "request_id": "gateway-20261216-formatter-889-0001",
      "operation": "rest.pull_requests.apply_artifact_patch",
      "target": {"repository": "mojtaba-arvin/ai-service-marketplace"},
      "params": {
        "pull_number": 889,
        "expected_head_sha": "3ccf3d8a1d678d56ff06f621f4ae49095004b69b",
        "expected_branch": "work/issue-338-execution",
        "artifact_id": 16972322624,
        "artifact_run_id": 49741859035,
        "artifact_name": "dart-format-pr-889-run-49741457708",
        "expected_source_run_id": 49741457708,
        "patch_sha256": "c441158a04e544b9e68415ff7caa5f445890e03d25fe26a693948344cd08b4b3",
        "metadata_sha256": "90ee5df8b8355429b08a2f302257b77f79f1710dba4c0b942d82a4ae3c75c634",
        "allowed_path_prefix": "apps/mobile-customer/"
      }
    }

The operation does not merge the PR. Keep the PR open and Draft until the resulting head's required checks reach terminal success and the normal review/merge gates pass.

## Manage deployment records (GH-010)

The Gateway can create, list, retire, and delete deployment records and statuses. Deployment creation requires explicit `auto_merge` and `required_contexts` values so GitHub defaults cannot silently merge a branch. These operations are repository-scoped and require the App installation to grant Deployments: read or write as appropriate. To delete a record, first create an `inactive` status, then submit `rest.deployments.delete` with the exact deployment ID, expected source SHA, and expected environment. The Gateway re-reads the deployment and latest status, rejects a mismatch or active record, performs deletion, and verifies absence. This removes a Deployment record only; it does not delete a GitHub Environment or alter its protection rules. Never use this capability to make a failed deployment look successful.

Example status request:

```text
gateway-request:v1
{
  "schema_version": 1,
  "request_id": "gateway-20261208-deployment-inactive-0001",
  "operation": "rest.deployment_statuses.create",
  "target": {"repository": "YOUR_OWNER/YOUR_TARGET_REPOSITORY"},
  "params": {
    "deployment_id": 123,
    "state": "inactive",
    "description": "Retired after verifying the deployment is no longer active"
  }
}
```

Then use `rest.deployments.delete` with `deployment_id`, `expected_sha` (the full 40-character source SHA), and `expected_environment` copied from the verified deployment record. Use a distinct request ID for each operation.

For multiple records, `rest.deployments.cleanup` accepts a `deployments` array of 1–50 objects, each containing exactly `deployment_id`, `expected_sha`, and `expected_environment`. It automatically transitions only terminal `success`, `failure`, or `error` records to `inactive`, verifies the status, deletes the record, and verifies absence. Records in `queued` or `in_progress`, records without status history, unknown states, and any environment/SHA mismatch are skipped and reported. The result is `partial` when any record is skipped or fails; inspect every item before retrying.

## Manage repository Environments (GH-019)

Use `rest.environments.list` and `rest.environments.get` to inspect Environment metadata and visible protection configuration. These operations do not expose secret or variable values.

`rest.environments.delete` is only for an Environment that is no longer needed. First inspect it and copy its exact `updated_at` and `config_sha256`. Then submit those values with `confirm_delete_protection_rules: true` and `confirm_delete_environment_secrets: true`. The Gateway independently scans the target's default-branch `.github/workflows/` and `templates/` files and refuses deletion if the name appears, if the scan is incomplete, or if any Deployment records remain for that Environment. After deletion it verifies that the Environment returns 404.

Deletion removes the Environment itself, all its protection rules and deployment-branch restrictions, and all Environment secrets/variables. It does not read or return secret plaintext. Do not use it to replace a required approval gate; migrate active workflows and verify their replacement security boundary first.

## Manage repository governance rulesets (GH-014)

GH-014 manages **repository-level rulesets only**. It does not expose arbitrary repository settings, organization rulesets, enterprise policies, or branch-protection mutation. The App installation must grant Administration: write, and the requester must be in the Gateway fork's trusted actor allowlist.

Use `rest.rulesets.list` and `rest.rulesets.get` to inspect existing policy before writing. For a new disposable ruleset, use `rest.rulesets.create` with the complete intended configuration. `rest.rulesets.update` replaces the supplied ruleset configuration; do not omit rules that should remain. `rest.rulesets.delete` removes the exact ruleset ID. Create/update return a read-back; delete verifies that the ruleset is absent.

For acceptance or experimentation, use a unique branch-name pattern and `enforcement: "disabled"`. Never test by weakening or deleting a ruleset that protects a real branch. GitHub remains the final authority for the actor's repository permissions and policy.

## Manage Issue milestones (GH-017)

GH-017 supports repository-scoped milestone listing, creation, updates, closure, and deletion through `rest.milestones.list/create/update/delete`. Closing is an update with `state: "closed"`; there is no separate close operation.

- List milestones with `rest.milestones.list`.
- Create with `rest.milestones.create` and a non-empty `title`; `description` and `due_on` are optional.
- Update with `rest.milestones.update`, supplying `milestone_number` and at least one field to change.
- Delete with `rest.milestones.delete`. Deletion is refused while open Issues remain assigned, and the Gateway verifies that the milestone is absent afterward.

These operations require Issues: read/write as appropriate and the App installation must include the exact target repository.

## Manage organization Projects v2 (GH-018)

> **Status: live Organization acceptance pending; this capability is not production-enabled yet.**

GH-018 is limited to **Organization-owned Projects v2**. It is not a personal Projects API. The GitHub App must have Organization Projects: read/write permission approved for the Organization, and the request must target an organization where the App has the required scope. The target repository installation must also provide the repository read permission needed for Issue/PR content.

Registered operations are:

- `graphql.projects.list` and `graphql.projects.fields` for organization Project discovery and field metadata.
- `graphql.projects.add_item` and `graphql.projects.remove_item` for Issue/PR item membership.
- `graphql.projects.update_field` for supported typed field values.

This code is not generally production-enabled until a real Organization installation completes live list, field read, item add/remove, field update/read-back, and unauthorized-scope rejection. A personal-account-owned Project cannot be used as substitute evidence. The separate maintainer-only personal Projects provisioner is documented independently and uses a different authorization model.

## Dispatch a target workflow

The `workflow.dispatch` operation requires `workflow`, `ref`, `inputs`, and `request_id_input`. The target workflow must declare the matching `workflow_dispatch` input and include it in its `run-name`, so Gateway can correlate the exact run. Caller inputs may use GitHub's scalar types: string, boolean, or number. Null, arrays, and objects are rejected; the payload is limited to 25 top-level inputs and 65,535 UTF-8 bytes. Gateway converts boolean and numeric values to the string representation required by GitHub's REST dispatch endpoint; GitHub then exposes them according to the declared workflow input type (including booleans as booleans in the `inputs` context). A dispatch accepted by GitHub is not a successful run. Read the correlated target run and verify its terminal conclusion.

Every dispatch acquires a durable atomic idempotency claim before a target token is minted or the workflow is dispatched. When `params.idempotency_key` is omitted, Gateway derives the claim from the exact target repository, workflow path, ref, and canonical workflow inputs. This prevents identical requests with different `request_id` values from dispatching twice, including concurrent submissions. The claim is a durable tombstone and is not automatically released after success or failure.

For an intentional repeat of the same workflow/ref/inputs, provide a new, unique `idempotency_key` for that intended execution. Reusing the same explicit key is rejected. Explicit keys are scoped to the target repository. Do not generate a new key merely to retry an ambiguous request: first inspect the existing target run and its terminal state.

After each durable queue scan, the queue workflow explicitly dispatches the lifecycle observer without creating a Gateway request tracker for the observer. This gives the observer a prompt reconciliation pass after admission; the periodic schedule remains a fallback for target runs that outlive the queue cycle.

## Preview and result comments

- `gateway-preview:v1` with `submitted_to_gateway_apply`: validation passed and the Apply workflow was dispatched. No target operation success is implied.
- `gateway-result:v1`: terminal Gateway result for the request. Read its request ID, operation, repository, capability ID, status, data, and workflow run URL.
- `ok`: operation completed and required verification passed.
- `dispatched`: workflow dispatch accepted and correlated to a target run; inspect the run's conclusion.
- `already_dispatched`: an existing dispatch is associated with the request ID; inspect that run rather than submitting again.
- `dispatched_unmatched`: GitHub accepted the dispatch but the run was not visible during bounded correlation. Search the target Actions runs for the exact request ID, verify workflow/ref/head SHA and terminal conclusion, and do not blindly redispatch.
- `partial`: a bounded GraphQL response is incomplete or contains partial data; use continuation metadata and do not treat it as complete.
- `error`: execution failed or was denied; inspect the sanitized failure category and workflow run.

A failed Apply workflow is not proof that no remote mutation happened. For ambiguous failures, inspect the target resource before retrying.

## Acknowledge a result

After reviewing the result and verifying any target-side effect, the original requester may comment exactly `/gateway ack` on the request Issue. The Gateway verifies that the commenter is the original Issue author and that a matching result exists, then records a `gateway-ack:v1` audit comment. If the Issue is still open, it is closed. Acknowledgement is optional for already-closed terminal requests.

Request Issues are never automatically deleted. The Issue body, result, workflow links, and optional acknowledgement are the audit trail. If a request needs more work, create a new Issue with a new request ID and link it to the previous one.

## Unconfirmed Gateway outcome receipts

A Gateway request Issue records only the Gateway operation. If Gateway cannot prove whether a mutation or dispatch took effect after its bounded checks, it publishes the available evidence and a structured `gateway-reconciliation:v1` notice, applies the `gateway-result-unconfirmed` audit label, and closes the source Issue as `not_planned`. The label is a search/filter index on a closed receipt, not an open task queue. Gateway does not assign an owner, set a due date, wait for an agent, or automatically replay an ambiguous operation.

An unresolved receipt means exactly that: Gateway could not safely establish the target-side effect. It does not claim that the operation definitely did not happen, and it does not claim target success. The mutation journal, request identity/digest, result comments, and workflow-run references remain available for an explicitly requested later investigation.

1. If an agent is explicitly asked to investigate, start from the closed Issue carrying `gateway-result-unconfirmed`.
2. Verify the immutable request ID/digest, Gateway queue marker, mutation journal, result comments, and exact workflow identity.
3. For `workflow.dispatch`, inspect the target run only to determine whether the Gateway dispatch occurred; target workflow execution, tests, PRs, and product acceptance remain the target agent's responsibility.
4. Never redispatch an ambiguous mutation or reuse its request ID. For ordinary operations, a separately justified repeat requires a new request and a fresh idempotency key. The only registered exception is `RELEASE_WORKFLOW_SAFE_TO_RETRY` for `rest.releases.publish_from_workflow`: create a distinct request with a new request ID/digest, `retry_of_issue_number` pointing to the closed predecessor, and the same semantic idempotency key. Gateway must verify the exact failed-or-cancelled tag-push receipt and complete artifact-expiry inventory, reuse the predecessor tombstone, preserve the annotated tag, and dispatch at most one correlated workflow run. If the exact published release already exists with complete uploaded assets, reconciliation closes the predecessor as completed without retry; drafts, partial assets, and unknown release states remain unresolved. No other receipt authorizes replay.
5. Do not reopen the Gateway receipt to track target work. Any follow-up implementation or remediation belongs in the target repository.

Legacy open `gateway-manual-review` / `gateway-reconciliation-required` Issues are migrated by the bounded legacy sweep: it records a final disposition, removes the old open-review labels, and closes the receipt. New requests must not create those open review tasks.

## Workflow dispatch idempotency

`workflow.dispatch` may include an optional `params.idempotency_key` (8–128 safe characters). Without an explicit key, Gateway derives a semantic key from the exact target repository, workflow, ref, and canonical inputs. Identical requests with different `request_id` values are rejected, including concurrent submissions. Supply a new unique explicit key only for an intentional repeat of the same workflow/ref/inputs. Reusing an explicit key is rejected. Gateway acquires the durable atomic claim before minting the target token or dispatching. Claims are durable and are not automatically released after success, failure, or cancellation.

The Gateway result remains `dispatched` to distinguish dispatch acceptance from target execution. Exact run correlation closes the Gateway receipt immediately, regardless of whether the target run is queued, in progress, successful, failed, or cancelled. A later target observer may add `data.target_workflow` with the exact run ID, URL, terminal status, conclusion, and observation time as audit evidence; it never reopens the Gateway receipt. Target failures and cancellations are followed up in the target repository.

## Guarded branch deletion request contract

For `rest.refs.delete`, use the exact confirmation key `confirm_no_linked_issue_work: true` (not `confirm_no_linked_work`). Include `expected_default_branch_sha`, `lifecycle_disposition`, and substantive `lifecycle_evidence` describing the reviewed branch, linked Issues/open PRs, active workflows, and whether unique content is preserved or intentionally discarded. For `DISCARD`, also set `confirm_unique_content_discard: true`. Gateway independently performs lifecycle preflight; caller evidence is not a substitute for those checks.

## Optional CLI adapter

The repository includes a protocol CLI adapter. It requires Python 3.12+ and an already-installed, authenticated GitHub CLI; it does not install packages or require a local clone. See [Gateway Protocol v1](../agent/protocol/gateway-protocol-v1.md) for the exact command and adapter contract.

## Safety rules

- Never submit credentials or secrets through an Issue.
- Never ask a target repository to store the Gateway App key, JWT, installation token, or PAT.
- Do not use arbitrary URLs, hosts, shell commands, or unregistered REST routes.
- Generic REST requires a catalogued repository-relative method/path pair; `/repos/...`, absolute URLs, traversal, and unsupported methods are rejected.
- Generic GraphQL is constrained to the target repository and reviewed operations. Unknown mutation roots fail closed.
- GH-005 ref deletion has an external race window: GitHub's delete-ref endpoint does not provide an atomic expected-SHA compare-and-delete.
- Topics updates replace the complete Topics list. Preserve existing topics when adding or removing one.
- Permission denial and rate limiting are different errors. Do not retry by broadening permissions.


## Release bundles built from an immutable tag by the protected default-branch workflow

By default, GH-008 `rest.releases.publish_bundle` requires the successful artifact workflow run's `head_sha` to equal the immutable release tag target SHA. Keep that strict same-SHA behavior for ordinary releases.

For a workflow that must execute from the protected default branch (for example, because the tag predates a runner/workflow fix) while explicitly checking out and building an older immutable source tag, supply `params.workflow_binding`. This is an opt-in, provenance-verified split binding; it does not relax the source-tag check.

The request must:
- use a successful `workflow_dispatch` run from the repository's live default branch;
- bind the exact run SHA and workflow path;
- include two distinct declared release assets: a provenance JSON and a release manifest JSON;
- declare safe dotted field paths and expected schema versions for both documents;
- bind both documents to the exact target source SHA, workflow run ID, release tag, and repository; the manifest must also match the source version and versionCode;
- include `version_code_file` so Gateway can verify the manifest versionCode against the immutable tag's source marker.

Example binding (the field selectors must match the JSON schemas actually emitted by the target workflow):

```json
{
  "workflow_binding": {
    "sha": "4c2c5ba24afba92f34a066ae79b1637099eeb789",
    "path": ".github/workflows/standalone-debug-release.yml",
    "provenance": {
      "asset_name": "provenance.json",
      "schema_version": "android.standalone-debug-release/v1",
      "source_sha_field": "sourceCommit",
      "workflow_run_id_field": "workflowRunId",
      "release_tag_field": "releaseTag"
    },
    "manifest": {
      "asset_name": "release-manifest.json",
      "schema_version": "android.release-manifest/v1",
      "source_sha_field": "source.androidSha",
      "workflow_run_id_field": "provenance.workflowRunId",
      "release_tag_field": "releaseTag",
      "repository_field": "source.repository",
      "version_field": "productVersion",
      "version_code_field": "compatibility.appVersionCode"
    }
  }
}
```

Gateway verifies the workflow SHA is the run's exact `head_sha`, the run path/event/branch match, and that workflow SHA remains an ancestor of the live default branch. It downloads only the artifact attached to that exact run, verifies every declared asset digest, then parses the exact downloaded provenance/manifest bytes. A caller-supplied source SHA alone is never trusted. The workflow binding is included in the release-bundle idempotency key. Any missing, malformed, mismatched, expired, or tampered evidence fails closed before draft creation or asset upload.
