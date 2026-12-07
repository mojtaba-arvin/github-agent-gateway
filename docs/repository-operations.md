# Opt-in repository operations

The ordinary `agent-task:v1` workflow remains read-only. This optional template adds three separately permissioned operations to a target repository:

- allowlisted `workflow_dispatch` using `Actions: write`;
- creation of one repository Issue label using `Issues: write` (with `Contents: read` only for protected-policy checkout);
- deletion of one exact unprotected branch using `Contents: write`.

The template is `templates/repository-operations.yml`. It must be installed through a reviewed PR as `.github/workflows/repository-operations.yml`. It is not part of the ordinary task runner. Each operation job fetches the public Gateway validator from the immutable `GATEWAY_SOURCE_SHA` pinned in the workflow; no `gateway/` package needs to be copied into the target repository. The fetch uses anonymous HTTPS and verifies the checked-out SHA before importing any validator code. Upgrade the pin only by reviewing the new Gateway source and changing the constant through a normal PR.

## Required protected policy

Copy `templates/repository-operations-policy.example.json` to `.github/repository-operations-policy.json` and edit it through a normal PR. Validate it against `schemas/repository-operations-policy-v1.schema.json`.

Each dispatch allowlist entry names one exact workflow file, requires the protected default branch as the dispatch ref, defines every accepted input, and reserves one required `request_id_input`. The target workflow must declare `workflow_dispatch` and expose that input in its `run-name`, for example:

```yaml
run-name: Maintenance request ${{ inputs.gateway_request_id }}
on:
  workflow_dispatch:
    inputs:
      gateway_request_id:
        description: Correlation ID supplied by the repository-operations executor
        required: true
        type: string
      mode:
        required: true
        type: choice
        options: [check, repair]
```

The request cannot select a ref, endpoint, API method, shell command, token, or secret. The executor supplies the default branch and the reserved request ID. Every other input must be explicitly allowlisted and satisfy its length and regular-expression constraints.

Set `label_creation.enabled` to `true` only if this repository deliberately enables trusted single-label creation. Set `branch_deletion.enabled` to `true` only if this repository deliberately enables the branch-delete operation. Leave both disabled unless explicitly required.

## Request formats

Workflow dispatch:

```text
agent-workflow-dispatch:v1
{
  "schema_version": 1,
  "request_id": "dispatch-20261206-001",
  "workflow": ".github/workflows/maintenance.yml",
  "inputs": {
    "mode": "check"
  }
}
```

Branch deletion:

```text
agent-branch-delete:v1
{
  "schema_version": 1,
  "request_id": "delete-20261206-001",
  "branch": "chore/obsolete-task",
  "expected_sha": "0123456789abcdef0123456789abcdef01234567"
}
```

The branch-delete request names one branch and its full expected lowercase commit SHA. The executor rejects the default branch, protected branches, branches used as the head or base of any open PR, invalid refs, stale SHAs, and replayed request IDs. It rechecks these conditions immediately before deletion, serializes delete jobs by branch, deletes only the exact `refs/heads/<branch>` ref, and verifies that the ref is absent afterward.

**GitHub limitation:** the REST delete-ref endpoint does not expose a compare-and-delete SHA precondition. The executor therefore performs a fresh exact-SHA check immediately before deletion and serializes its own requests, but an external push racing in the tiny interval between the final read and DELETE cannot be made atomically impossible through this API. If atomic compare-and-delete is a hard requirement, keep branch deletion disabled.


Label creation:

```text
agent-label-create:v1
{
  "schema_version": 1,
  "request_id": "label-20261207-001",
  "name": "evidence-required",
  "color": "B60205",
  "description": "Requires verifiable acceptance evidence"
}
```

The label operation accepts exactly one label definition. The name is 1-50 characters, the color is six hexadecimal characters without `#`, and the description is at most 100 characters. Only the authenticated trusted actor can request it. The preview binds the repository, default-branch head, policy SHA, source event/actor, request ID, requested values, and existing-label state. Apply re-fetches the source request, rejects replay and state drift, and creates the label only when no case-insensitive name match exists. An existing label is reported as `already_exists_unchanged`; its color and description are never modified. The created label is read back and verified. The apply job has `Issues: write` and `Contents: read` only; no App key, PAT, Actions write, or repository-administration permission is used.

## Label-only installation profile

For a target repository that needs only repository-label creation, prefer `templates/label-create.yml` instead of the general `repository-operations.yml`. The dedicated profile contains only the preview and create-label jobs: preview has exactly `contents: read` and `issues: read`; apply has exactly `contents: read` and `issues: write`. It does not contain workflow dispatch, branch deletion, `actions: write`, `contents: write`, or a privileged Environment. It uses the same strict `agent-label-create:v1` request and immutable validator-source pin.

Use a target policy with `workflows: {}`, `branch_deletion.enabled: false`, and `label_creation.enabled: true`. The empty workflow map is intentional: it does not enable workflow dispatch.

## Approval and permissions

- Preview has only read permissions and creates a digest over repository, default branch/head, protected policy SHA, request/event/actor identity, exact operation inputs, and current branch/workflow state.
- Label creation receives `Issues: write` and `Contents: read` only for checking out the protected policy; it does not use the privileged `github-admin` Environment because it has no App credential or repository-administration scope. Existing labels are never updated or deleted.
- Workflow dispatch receives only `Actions: write`; it is available only to a trusted actor and only for an explicitly allowlisted workflow/ref/input set. It does not use a privileged Environment because the dispatched workflow itself must be harmless and policy-bounded.
- Branch deletion receives `Contents: write`, `Issues: write`, and `Actions: read`; it waits at `github-admin` and verifies that the Environment has an independent required reviewer, Prevent self-review, and a deployment branch policy restricted to the protected default branch.
- Each apply job re-fetches the source Issue/comment, verifies the body and digest, re-reads current state, and fails closed on drift.
- No App key, PAT, installation token, arbitrary GitHub API proxy, force push, branch-protection bypass, bulk deletion, or task-v1 write permission is introduced.
- The Environment must be configured with the intended reviewer controls and protected-default-branch deployment policy before enabling the template.

A successful workflow-dispatch API response means only that GitHub accepted the dispatch request. It does not mean the dispatched workflow completed successfully. Read back the target workflow run and verify its exact `run-name`/request ID and terminal result separately.

## Rollout

1. Merge and review the Gateway parser, schema, tests, and template.
2. Install the template and policy through a target-repository PR.
3. Configure the `github-admin` Environment in that target repository.
4. Dispatch a harmless workflow whose only effect is a read-only check; verify the exact run.
5. Keep branch deletion disabled until a disposable-repository test proves the protected path and exact-ref read-back. Enable only on repositories where the owner accepts the REST API's non-atomic delete limitation.


## Connector capability distinction and acceptance evidence

Documentation maintenance is tracked in [#104](https://github.com/mojtaba-arvin/github-agent-gateway/issues/104).

Applying or removing an existing Issue/pull-request label is a connector-direct operation when the connected GitHub integration exposes it. Creating a repository-level label definition is a different API operation and is not exposed by that integration. Use the fixed `label.create` workflow only for the latter; do not route ordinary label application/removal through Gateway.

For a label-only installation, the dedicated workflow is preferred over the combined operations workflow. Verify the exact immutable `GATEWAY_SOURCE_SHA`, protected target policy, and workflow permissions before merge. A smoke test must prove both the read-only preview and create-only apply path, then read the label back and compare the exact requested name, uppercase six-character color, and description. Keep the created smoke-test label unless its separate cleanup is explicitly authorized. A successful smoke test for label creation does not qualify workflow dispatch, branch deletion, App-backed metadata administration, or release publication.
