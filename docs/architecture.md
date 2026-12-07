# GitHub Agent Gateway architecture

## Design decision: three explicit execution paths

The Gateway is a public validator library and workflow collection. It does not use `mojtaba-arvin/commands` as a runtime dependency. It has no arbitrary API proxy, generic shell endpoint, external runner, MCP server, or permanent worker. A separate protected control-plane workflow uses the owner's GitHub App for a strict allowlist of administrative operations; it is not part of task-v1.

Every target repository is an independent security and execution boundary. When opted in, its protected default branch contains:
- `.github/agent-policy.json`: trusted numeric actor IDs, enabled task types, and the pinned gateway SHA.
- `.github/workflows/agent-task.yml`: a copy of the public workflow template.
- `.github/agent-tasks/{test,build,inspect}.sh`: fixed, reviewed scripts for enabled task types.

## Choose the right path

1. **Supported GitHub API operation:** ChatGPT uses its connected GitHub integration directly. No Actions run is required.
2. **Unsupported privileged operation:** submit a strict `agent-admin:v1` request to the Gateway. The control-plane workflow validates the owner actor, produces a digest-bound preview, dispatches an apply workflow as `github-actions[bot]`, waits for the protected `github-admin` Environment approval, and mints a one-repository scoped App token only after approval. The first rollout only seeds the clean template repository.
3. **Git/shell/build/test operation:** if the target repository has opted in and Actions are enabled, create a marked Issue or comment in that same repository. Its own workflow validates and runs the task.
4. **Actions disabled:** connector-direct API operations and the Gateway control plane may remain available independently, but target repository execution is unavailable. The gateway never relays task-v1 through another repository.

## Request lifecycle

1. ChatGPT creates an Issue or comment in the target repository. The complete body begins with `agent-task:v1` and contains the strict task-v1 JSON object.
2. GitHub emits an Issue or Issue-comment event. PRs and PR comments are excluded.
3. The target workflow reads `.github/agent-policy.json` from the target default branch.
4. The validator uses authenticated `github.actor_id`, not a body-supplied identity, and compares it with `trusted_actor_ids`.
5. The workflow checks out the public gateway at the exact immutable `gateway_ref` SHA, validates the task envelope, fetches the target SHA, and proves merged ancestry against the current default-branch HEAD.
6. A separate job checks out the requested full commit SHA from the same target repository and invokes `.github/agent-tasks/{task_type}.sh`.
7. The Issue/comment is the request record; the target repository's Actions run and logs are the execution record.

## Security boundaries

- Issue/comment bodies are untrusted input. Authorization comes only from the authenticated event actor ID compared with policy on the protected default branch.
- The workflow itself must exist on the default branch. It ignores PRs and requires the event ref to be that default branch.
- Gateway and target checkouts use immutable commit SHAs and disable persisted checkout credentials.
- The task job has only `contents: read`. No App private key, installation token, PAT, environment secret, or central credential is passed to the task script.
- A task script runs repository code and therefore must be treated as code execution. The workflow fetches the requested full SHA and requires it to be an ancestor of the current protected default-branch HEAD before execution. Unmerged PR/fork commits and stale non-ancestor refs are rejected.
- Protect the policy, workflow, and task scripts with ordinary PR governance. Never expose production credentials, private data, write tokens, or deployment environments to the task job.
- Do not use `pull_request_target` or execute untrusted PR code with secrets.

## Public-repository resource-use consideration

A matching Issue/comment starts the read-only validation job before actor authorization is evaluated. An unauthorized actor cannot reach the execution job, but may still cause a short validation run in a public repository. Restrict issue/comment interactions where appropriate and monitor Actions usage. Numeric actor authorization remains mandatory; repository interaction restrictions are an additional cost-control measure, not a replacement.

## State, audit, retries, and limits

This is deliberately not a distributed queue. There is no global priority scheduler, lease manager, cross-repository concurrency coordinator, preemption, or automatic stale-run reconciler. Each matching event starts an independent run. Delivery is not exactly-once; manual reruns may execute the task script again. Scripts should be idempotent and safe to rerun.

There is no cross-repository dispatch. Target code never runs in this public gateway repository's Actions.

## GitHub identity and credentials

ChatGPT's existing GitHub integration performs direct API operations under its connected identity. Target task-v1 workflows use only the target repository's built-in read-only `GITHUB_TOKEN`; they do not need or receive a custom GitHub App private key, installation token, PAT, or central secret.

The existing Gateway GitHub App private key (`GATEWAY_APP_PRIVATE_KEY`) is configured and consumed **only in `mojtaba-arvin/github-agent-gateway`**, as a secret in this repository's protected `github-admin` Environment. It must never be copied into `commands` or any target repository, including as a repository/Environment secret, variable, file, workflow input, artifact, Issue/comment, or log. The App JWT is created only inside the Gateway workflow. After protected approval, the Gateway uses the pinned official `actions/create-github-app-token` action to mint a short-lived installation token scoped to the exact target repository and minimum required permissions. That token is consumed inside the Gateway workflow and is never forwarded to target workflows or agent-controlled code.

Do not confuse the Gateway App identity with ChatGPT's connected GitHub integration identity. They are separate credentials and permission grants.


## Optional repository-local operations

Repository operations are separate from task-v1 and from the Gateway's App-backed control-plane workflows. They are opt-in, fixed contracts installed into each target repository through a reviewed PR. The current operation set includes allowlisted workflow dispatch, guarded single-branch deletion, and create-only repository label creation. Each operation has its own request marker, validator, permission scope, policy flag, and read-back behavior. See [repository operations](repository-operations.md).

### Label creation is not label application

The connected GitHub integration can apply or remove an existing label on an Issue or pull request. It cannot create a repository-level label definition. The Gateway therefore provides a narrow `label.create` operation for that missing API capability. Prefer `templates/label-create.yml` when label creation is the only required capability; install it as `.github/workflows/agent-label-create.yml`. Its preview uses `contents: read` and `issues: read`; its apply job uses `contents: read` and `issues: write`. It does not use `actions: write`, `contents: write`, an App credential, a PAT, or the protected `github-admin` Environment. The operation creates at most one label per request, never changes or deletes an existing label, binds request/event/actor/policy/default-branch state into a digest, prevents replay, and verifies the created label by read-back.

The App-backed seed and repository-metadata operations remain separately governed by the protected control-plane architecture. Release execution remains a separate capability with its own implementation and provisioning gates. Neither capability is part of task-v1 or implied by label creation.

See [control-plane-architecture.md](control-plane-architecture.md) and [control-plane-provisioning.md](control-plane-provisioning.md) for the owner-App workflow and its activation requirements.


## Projects v2 management

A separate opt-in workflow, documented in [Projects v2 operations](projects-v2.md), provisions a user-owned Projects v2 board from a bounded list of open Issues in the invoking repository. It uses a strict typed request, read-only digest-bound preview, bot-triggered handoff, protected owner approval, and a dedicated Projects credential available only to the apply job. The executor runs fixed GraphQL operations only, links the project to the repository, adds missing Issue items, creates Priority/Workstream fields, and verifies read-back. It does not expose a generic GraphQL proxy and does not change task-v1's read-only contract.
